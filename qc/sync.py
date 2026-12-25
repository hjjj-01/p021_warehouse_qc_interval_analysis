import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from filelock import FileLock, Timeout
from sqlalchemy import delete, insert, select

from .db import Batch, DashboardAlert, Fact
from .domain import SYNC_WAREHOUSES, TZ, VISIBLE_WAREHOUSES, is_excluded_employee, local_now, make_intervals

class SyncError(ValueError):
    pass


def yesterday():
    return datetime.now(TZ).date() - timedelta(days=1)


EMPLOYEE_SCOPE_FILE = "haochun-qc-employees.json"
EMPLOYEE_SCOPE_PAGE_SIZE = 1000
DEFAULT_EMPLOYEES_URL = "https://xyx.lspuda.top/data-platform/api/v1/employees"


class EmployeeReader:
    """Read the current active QC employee roster from P020."""

    def __init__(self, url, token, client):
        self.url = url.rstrip("/")
        self.token, self.client = token, client

    def page(self, page):
        response = self.client.get(
            self.url,
            headers={"Authorization": "Bearer " + self.token},
            params={
                "warehouse": "haochun",
                "status": "active",
                "page": page,
                "page_size": EMPLOYEE_SCOPE_PAGE_SIZE,
            },
        )
        response.raise_for_status()
        data = response.json()
        if (
            not isinstance(data, dict)
            or type(data.get("total")) is not int
            or data["total"] < 0
            or data.get("page") != page
            or data.get("page_size") != EMPLOYEE_SCOPE_PAGE_SIZE
            or not isinstance(data.get("items"), list)
        ):
            raise SyncError("中台质检员名单分页信息无效")
        return data

    def read(self):
        first = self.page(1)
        total = first["total"]
        rows = list(first["items"])
        pages = max(1, (total + EMPLOYEE_SCOPE_PAGE_SIZE - 1) // EMPLOYEE_SCOPE_PAGE_SIZE)
        if len(rows) != min(total, EMPLOYEE_SCOPE_PAGE_SIZE):
            raise SyncError("中台质检员名单缺页")
        for page in range(2, pages + 1):
            data = self.page(page)
            if data["total"] != total or len(data["items"]) != min(
                EMPLOYEE_SCOPE_PAGE_SIZE, total - len(rows)
            ):
                raise SyncError("中台质检员名单分页发生变化")
            rows.extend(data["items"])
        employee_ids = set()
        for row in rows:
            if not isinstance(row, dict):
                raise SyncError("中台质检员名单记录格式无效")
            employee_no = str(row.get("employee_no") or "").strip()
            warehouse_id = str(row.get("haochun_id") or "").strip()
            if (
                employee_no
                and row.get("warehouse") == "haochun"
                and row.get("status") == "active"
                and row.get("job") == "质检员"
            ):
                employee_ids.add(employee_no)
                if warehouse_id:
                    employee_ids.add(warehouse_id)
        return employee_ids


def _scope_path(runtime):
    return Path(runtime) / EMPLOYEE_SCOPE_FILE


def _read_scope_cache(runtime):
    path = _scope_path(runtime)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = data.get("employee_ids")
        if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
            return None, None
        return {value for value in ids if value}, data.get("refreshed_on")
    except (OSError, ValueError, TypeError):
        return None, None


def refresh_employee_scope(env, runtime, *, force=False):
    """Refresh once per day, falling back to the last successful roster."""
    cached, refreshed_on = _read_scope_cache(runtime)
    current_day = datetime.now(TZ).date().isoformat()
    if cached is not None and refreshed_on == current_day and not force:
        return cached, False
    base_url = env.get("P020_EMPLOYEES_URL") or DEFAULT_EMPLOYEES_URL
    if not base_url or not env.get("P021_SERVICE_TOKEN"):
        if cached is not None:
            return cached, False
        return None, False
    try:
        with httpx.Client(timeout=30) as client:
            employee_ids = EmployeeReader(base_url, env["P021_SERVICE_TOKEN"], client).read()
        path = _scope_path(runtime)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(
                {"refreshed_on": current_day, "employee_ids": sorted(employee_ids)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        temporary.replace(path)
        return employee_ids, employee_ids != (cached or set())
    except (httpx.HTTPError, SyncError, OSError, ValueError, TypeError, KeyError):
        if cached is not None:
            return cached, False
        raise


class HubReader:
    def __init__(self, url, token, client, public=None):
        self.token, self.client = token, client
        # P020's personal external token is accepted by the public read API.
        # The older internal route only accepts the dedicated integration
        # secret, so select the matching contract automatically.
        self.public = token.startswith("dp_") if public is None else public
        suffix = "/api/v1/qc-scans" if self.public else "/api/internal/qc-scans"
        self.url = url.rstrip("/") + suffix

    def page(self, warehouse, day, page, revision="", partial=False, snapshot=""):
        requested_page = 1 if self.public and page == 0 else page
        if self.public:
            params = {"warehouse": warehouse, "day": day.isoformat(),
                      "page": requested_page, "page_size": 1000}
        else:
            params = {"warehouse": warehouse, "day": day.isoformat(), "page": page,
                      "revision": revision, "pageSize": 1000,
                      "partial": str(partial).lower(), "snapshot": snapshot}
        response = self.client.get(self.url, headers={"Authorization": "Bearer " + self.token},
                                   params=params)
        response.raise_for_status()
        data = response.json()
        if (not isinstance(data, dict) or data.get("warehouse") != warehouse or data.get("date") != day.isoformat()
                or data.get("page") != requested_page or type(data.get("total")) is not int or data["total"] < 0
                or type(data.get("page_size")) is not int or data["page_size"] < 1
                or data.get("status") not in {"ok", "pending", "failed"}):
            raise SyncError("中台分区或分页信息无效")
        if self.public and page == 0:
            return {**data, "page": 0, "items": []}
        return data


def _store_rows(db, day, warehouse, rows, employee_ids=None):
    rows = [
        row for row in rows
        if not is_excluded_employee(row.get("employee_name"))
        and (employee_ids is None or str(row.get("employee_id") or "").strip() in employee_ids)
    ]
    db.execute(delete(Fact).where(Fact.day == day, Fact.warehouse == warehouse))
    pending = []
    for index, fact in enumerate(make_intervals(rows)):
        pending.append({"day": day, "warehouse": warehouse, "ordinal": index,
                        "employee_id": fact["employee_id"], "employee_name": fact["employee_name"],
                        "sku": fact["sku"], "evidence": fact})
        if len(pending) == 500:
            db.execute(insert(Fact), pending)
            pending.clear()
    if pending:
        db.execute(insert(Fact), pending)


def filter_existing_facts(sessions, employee_ids=None):
    """Apply the employee scope to facts imported before the scope was added."""
    affected = set()
    with sessions.begin() as db:
        rows = list(db.scalars(select(Fact).order_by(Fact.day, Fact.warehouse, Fact.ordinal)))
        partitions = {}
        for row in rows:
            partitions.setdefault((row.day, row.warehouse), []).append(row)
        for (day, warehouse), partition in partitions.items():
            kept = [row for row in partition
                    if row.warehouse in VISIBLE_WAREHOUSES
                    and not is_excluded_employee(row.employee_name)
                    and (employee_ids is None or row.employee_id in employee_ids)]
            if len(kept) == len(partition):
                continue
            affected.add(day)
            db.execute(delete(Fact).where(Fact.day == day, Fact.warehouse == warehouse))
            values = [{"day": day, "warehouse": warehouse, "ordinal": ordinal,
                       "employee_id": row.employee_id, "employee_name": row.employee_name,
                       "sku": row.sku, "evidence": row.evidence}
                      for ordinal, row in enumerate(kept)]
            if values:
                db.execute(insert(Fact), values)
            batch = db.get(Batch, (day, warehouse))
            if batch is not None:
                batch.total = len(values)
        stale_alerts = list(db.scalars(select(DashboardAlert)))
        for alert in stale_alerts:
            if (
                alert.warehouse not in VISIBLE_WAREHOUSES
                or is_excluded_employee(alert.employee_name)
                or (employee_ids is not None and alert.employee_id not in employee_ids)
            ):
                db.delete(alert)
    return affected


def save_status(db, day, warehouse, status, message):
    batch = db.get(Batch, (day, warehouse))
    if batch is None:
        batch = Batch(day=day, warehouse=warehouse)
        db.add(batch)
    batch.checked, batch.status, batch.message = local_now(), status, message[:240]
    return batch


def import_partition(sessions, hub, day, warehouse, employee_ids=None):
    head = hub.page(warehouse, day, 0)
    revision = head["revision"]
    with sessions() as db:
        existing = db.get(Batch, (day, warehouse))
        old_revision = existing.revision if existing else None

    rows = None
    if not revision and (head["status"] == "ok" or head["total"]):
        raise SyncError("中台缺少成功批次标识")
    # Retry a failed or incomplete local import even when the upstream
    # revision is unchanged. A previous request may have failed after the
    # metadata page was saved but before all detail pages were written.
    should_import = revision and (
        revision != old_revision or existing is None or existing.status != "ok" or not existing.published
        or (existing.total == 0 and head["total"] > 0)
    )
    if should_import:
        rows = []
        size, total = head["page_size"], head["total"]
        for offset in range(0, total, size):
            page = hub.page(warehouse, day, offset // size + 1, revision)
            if (page["revision"] != revision or page["total"] != total or page["page_size"] != size
                    or not isinstance(page["items"], list)
                    or len(page["items"]) != min(size, total - offset)):
                raise SyncError("中台分页发生变化或缺页")
            rows.extend(page["items"])
        fingerprint = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False,
                                                separators=(",", ":")).encode()).hexdigest()
        if fingerprint != revision or len({row["event_id"] for row in rows}) != total:
            raise SyncError("流水批次校验失败")
    filtered_rows = [
        row for row in rows
        if not is_excluded_employee(row.get("employee_name"))
        and (employee_ids is None or str(row.get("employee_id") or "").strip() in employee_ids)
    ] if rows is not None else None
    with sessions.begin() as db:
        batch = save_status(db, day, warehouse, head["status"], head["message"])
        if rows is not None:
            _store_rows(db, day, warehouse, filtered_rows, employee_ids)
        if revision:
            batch.revision, batch.published = revision, head["published"]
            if filtered_rows is not None:
                batch.total = len(filtered_rows)
    return head["status"]


def import_partial_partition(sessions, hub, day, warehouse, employee_ids=None):
    head = hub.page(warehouse, day, 0, partial=True)
    if head["status"] == "failed" and head["total"] <= 0:
        raise SyncError(head["message"] or "中台当天增量尚未可用")
    total, size = head["total"], head["page_size"]
    rows = []
    for offset in range(0, total, size):
        page = hub.page(warehouse, day, offset // size + 1, partial=True, snapshot=head.get("snapshot", ""))
        if (page["page_size"] != size or page["total"] != total
                or not isinstance(page["items"], list)
                or len(page["items"]) != min(size, total - offset)):
            raise SyncError("中台当天增量分页发生变化或缺页")
        rows.extend(page["items"])
    rows = [
        row for row in rows
        if not is_excluded_employee(row.get("employee_name"))
        and (employee_ids is None or str(row.get("employee_id") or "").strip() in employee_ids)
    ]
    with sessions.begin() as db:
        _store_rows(db, day, warehouse, rows, employee_ids)
        batch = save_status(db, day, warehouse, head["status"], head["message"])
        batch.total = len(rows)
        batch.published = head["published"]
    return head["status"]


def sync_partial_day(sessions, hub, day, lock_dir, employee_ids=None):
    if type(day) is not date or day > datetime.now(TZ).date():
        raise ValueError("当天增量日期无效")
    outcomes = {}
    try:
        with FileLock(str(lock_dir / f"partial-sync-{day}.lock"), timeout=0):
            for warehouse in SYNC_WAREHOUSES:
                try:
                    outcomes[warehouse] = import_partial_partition(sessions, hub, day, warehouse, employee_ids)
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    message = str(exc) if isinstance(exc, SyncError) else "中台当天增量读取失败"
                    with sessions.begin() as db:
                        save_status(db, day, warehouse, "failed", message)
                    outcomes[warehouse] = "failed"
    except Timeout:
        return {w: "busy" for w in SYNC_WAREHOUSES}
    return outcomes


def sync_day(sessions, hub, day, lock_dir, employee_ids=None):
    if type(day) is not date or day > yesterday():
        raise ValueError("只支持已结束的作业日")
    outcomes = {}
    try:
        with FileLock(str(lock_dir / f"sync-{day}.lock"), timeout=0):
            for warehouse in SYNC_WAREHOUSES:
                try:
                    outcomes[warehouse] = import_partition(sessions, hub, day, warehouse, employee_ids)
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    if isinstance(exc, SyncError):
                        message = str(exc)
                    elif isinstance(exc, httpx.HTTPStatusError):
                        message = f"中台接口返回 HTTP {exc.response.status_code}"
                    else:
                        message = "中台连接失败或响应格式异常"
                    with sessions.begin() as db:
                        save_status(db, day, warehouse, "failed", message)
                    outcomes[warehouse] = "failed"
    except Timeout:
        return {w: "busy" for w in SYNC_WAREHOUSES}
    return outcomes
