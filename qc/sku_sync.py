"""Synchronize the current SKU catalog from P020 and re-evaluate local facts."""
from datetime import datetime

import httpx
from sqlalchemy import delete, insert, select

from . import dashboard
from .db import Fact, SkuCatalog, SkuSyncState
from .domain import TZ, local_now


PAGE_SIZE = 1000
ENDPOINT = "/api/v1/product-skus"
SEASONS = {"夏季": "夏季款", "夏季款": "夏季款", "冬季": "冬季款", "冬季款": "冬季款",
           "四季款": "四季款"}
METHODS = {"A": "全检", "全检": "全检", "H": "半检", "半检": "半检"}


class SkuSyncError(ValueError):
    pass


def _text(value, field, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 240:
        raise SkuSyncError(f"SKU 基础数据字段 {field} 无效")
    return value.strip()


def _normalize(row):
    if not isinstance(row, dict):
        raise SkuSyncError("SKU 基础数据记录格式无效")
    sku = _text(row.get("sku_code"), "sku_code")
    raw_season = row.get("season")
    season = None if raw_season is None or not str(raw_season).strip() else SEASONS.get(str(raw_season).strip())
    if raw_season is not None and season is None:
        raise SkuSyncError(f"SKU {sku} 季节值无效")
    raw_method = row.get("inspect_type")
    method = None if raw_method is None or not str(raw_method).strip() else METHODS.get(str(raw_method).strip())
    if raw_method is not None and method is None:
        raise SkuSyncError(f"SKU {sku} 质检方式无效")
    return {"sku_code": sku, "sku_name": _text(row.get("sku_name"), "sku_name", optional=True),
            "season": season, "method": method}


class Reader:
    def __init__(self, url, token, client):
        self.url = url.rstrip("/") + ENDPOINT
        self.token, self.client = token, client

    def page(self, page):
        response = self.client.get(
            self.url,
            headers={"Authorization": "Bearer " + self.token},
            params={"page": page, "page_size": PAGE_SIZE},
        )
        response.raise_for_status()
        data = response.json()
        if (
            not isinstance(data, dict)
            or type(data.get("total")) is not int
            or data["total"] < 0
            or data.get("page") != page
            or data.get("page_size") != PAGE_SIZE
            or not isinstance(data.get("items"), list)
        ):
            raise SkuSyncError("中台 SKU 基础数据分页信息无效")
        return data

    def read(self):
        first = self.page(1)
        total = first["total"]
        if total <= 0:
            raise SkuSyncError("中台 SKU 基础数据为空")
        rows = list(first["items"])
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if len(rows) != min(total, PAGE_SIZE):
            raise SkuSyncError("中台 SKU 基础数据缺页")
        for page in range(2, pages + 1):
            data = self.page(page)
            if data["total"] != total or len(data["items"]) != min(PAGE_SIZE, total - len(rows)):
                raise SkuSyncError("中台 SKU 基础数据分页发生变化")
            rows.extend(data["items"])
        normalized = [_normalize(row) for row in rows]
        if len({row["sku_code"] for row in normalized}) != total:
            raise SkuSyncError("中台 SKU 基础数据存在重复编码")
        return normalized, first.get("collected_at") or datetime.now(TZ).isoformat(timespec="seconds")


def _state(db):
    row = db.get(SkuSyncState, 1)
    if row is None:
        row = SkuSyncState(id=1, status="never", message="", total=0)
        db.add(row)
        db.flush()
    return row


def state(sessions):
    with sessions() as db:
        row = db.get(SkuSyncState, 1)
        if row is None:
            return {"status": "never", "message": "尚未同步 SKU 基础数据", "checked": None,
                    "collected_at": None, "total": 0, "has_snapshot": False}
        return {"status": row.status, "message": row.message, "checked": row.checked,
                "collected_at": row.collected_at, "total": row.total,
                "has_snapshot": db.scalar(select(SkuCatalog.sku_code).limit(1)) is not None}


def _replace_and_rebuild(sessions, rows, collected_at):
    with sessions.begin() as db:
        db.execute(delete(SkuCatalog))
        for offset in range(0, len(rows), PAGE_SIZE):
            db.execute(insert(SkuCatalog), [dict(row, collected_at=collected_at)
                                            for row in rows[offset:offset + PAGE_SIZE]])
        attributes = {row["sku_code"]: row for row in rows}
        facts = list(db.scalars(select(Fact).order_by(Fact.day, Fact.warehouse, Fact.ordinal)))
        affected_days = set()
        for fact in facts:
            current = attributes.get(fact.sku)
            evidence = dict(fact.evidence)
            evidence["season"] = current["season"] if current else None
            evidence["sku_season"] = current["season"] if current else None
            evidence["method"] = current["method"] if current else None
            if current and current["sku_name"]:
                evidence["sku_name"] = current["sku_name"]
            if evidence != fact.evidence:
                fact.evidence = evidence
                affected_days.add(fact.day)
        for day in sorted(affected_days):
            dashboard.rebuild_day(db, day)
        row = _state(db)
        row.status, row.message, row.checked = "ok", "", local_now()
        row.collected_at, row.total = collected_at, len(rows)
    return len(facts), len(affected_days)


def sync(env, sessions, client=None):
    if not env.get("P020_BASE_URL") or not env.get("P021_SERVICE_TOKEN"):
        raise SkuSyncError("尚未配置 P020_BASE_URL 或 P021_SERVICE_TOKEN")
    with sessions.begin() as db:
        row = _state(db)
        row.status, row.message, row.checked = "running", "正在同步 SKU 基础数据", local_now()
    owned = client is None
    client = client or httpx.Client(timeout=60)
    try:
        rows, collected_at = Reader(env["P020_BASE_URL"], env["P021_SERVICE_TOKEN"], client).read()
        facts, days = _replace_and_rebuild(sessions, rows, collected_at)
        return {"status": "ok", "total": len(rows), "facts": facts, "days": days, "collected_at": collected_at}
    except Exception as exc:
        message = str(exc) if isinstance(exc, SkuSyncError) else "中台 SKU 基础数据读取失败"
        with sessions.begin() as db:
            row = _state(db)
            row.status, row.message, row.checked = "failed", message[:240], local_now()
        if isinstance(exc, SkuSyncError):
            raise
        raise SkuSyncError(message) from exc
    finally:
        if owned:
            client.close()
