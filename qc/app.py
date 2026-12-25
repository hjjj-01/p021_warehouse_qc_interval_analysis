from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
import logging
import os
from pathlib import Path
from threading import Lock, Thread
from typing import Annotated, Literal

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx
from urllib.parse import quote
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import report
from .db import Batch, Rule, database
from .domain import RuleEdit, STATUSES, SYNC_WAREHOUSES, TZ, VISIBLE_WAREHOUSES, Warehouse, local_now
from .sync import (HubReader, filter_existing_facts, refresh_employee_scope,
                   sync_day, sync_partial_day, yesterday)
from . import dashboard, sku_sync
from .version import VERSION

ROOT = Path(__file__).resolve().parents[1]
MAX_DASHBOARD_RANGE_DAYS = 31


def dashboard_range(day: date | None, start: date | None, end: date | None):
    """Validate an explicit inclusive dashboard range.

    A legacy single-day request keeps its historical endpoint behavior. New
    callers send both start and end and receive at most 31 calendar days.
    """
    if start is None and end is None:
        return None, None
    start = start or end
    end = end or start
    if start > end:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    if (end - start).days + 1 > MAX_DASHBOARD_RANGE_DAYS:
        raise HTTPException(422, "看板时间范围最多选择31个自然日")
    return start, end


def version(row):
    return {"id": row.id if row else 0, "effective_at": row.effective_at if row else None,
            "entries": row.entries if row else [], "break_minutes": row.break_minutes if row else None}


def configure():
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    runtime = Path(env.get("QC_RUNTIME") or ROOT / "runtime")
    runtime.mkdir(parents=True, exist_ok=True)
    sessions = database(env.get("QC_DATABASE_URL") or ("sqlite:///" + (runtime / "qc.sqlite3").as_posix()))
    return env, runtime, sessions


def refresh(env, runtime, sessions, day, employee_ids=None):
    if not env.get("P020_BASE_URL") or not env.get("P021_SERVICE_TOKEN"):
        raise ValueError("尚未配置 P020_BASE_URL 或 P021_SERVICE_TOKEN")
    with httpx.Client(timeout=30) as client:
        hub = HubReader(env["P020_BASE_URL"], env["P021_SERVICE_TOKEN"], client)
        result = sync_day(sessions, hub, day, runtime, employee_ids)
        with sessions.begin() as db:
            dashboard.rebuild_day(db, day)
        return result


def refresh_recent_missing(env, runtime, sessions, employee_ids=None):
    """Backfill recent complete days missed while P021 was unavailable."""
    last_complete_day = yesterday()
    for offset in range(8):
        day = last_complete_day - timedelta(days=offset)
        with sessions() as db:
            batches = {
                row.warehouse: row
                for row in db.scalars(select(Batch).where(Batch.day == day))
            }
            complete = all(
                batches.get(warehouse) is not None
                and batches[warehouse].status == "ok"
                and batches[warehouse].revision
                for warehouse in SYNC_WAREHOUSES
            )
        if complete:
            continue
        try:
            refresh(env, runtime, sessions, day, employee_ids)
        except Exception:
            logging.exception("补同步近期作业日 %s 失败", day)


def create_app(sessions=None, *, env=None, runtime=None):
    if sessions is None:
        env, runtime, sessions = configure()
    env = env or {}
    connected = bool(env.get("P020_BASE_URL") and env.get("P021_SERVICE_TOKEN"))
    sku_sync_lock = Lock()
    sku_launch_lock = Lock()

    def ensure_visible_warehouse(warehouse):
        if warehouse is not None and warehouse not in VISIBLE_WAREHOUSES:
            raise HTTPException(404, "当前仅展示好春仓数据")
        return warehouse

    employee_scope = {"ids": None}

    def apply_employee_scope(employee_ids):
        employee_scope["ids"] = employee_ids
        affected_days = filter_existing_facts(sessions, employee_ids)
        if affected_days:
            with sessions.begin() as db:
                for affected_day in affected_days:
                    dashboard.rebuild_day(db, affected_day)

    def refresh_scope():
        try:
            employee_ids, changed = refresh_employee_scope(env, runtime)
            if employee_ids is None:
                logging.warning("中台质检员名单不可用，继续使用现有员工过滤范围")
                return
            if employee_scope["ids"] is None or changed:
                apply_employee_scope(employee_ids)
        except httpx.HTTPStatusError as exc:
            logging.warning("中台质检员名单接口返回 HTTP %s，继续使用现有员工过滤范围", exc.response.status_code)
        except Exception:
            logging.exception("读取中台好春仓质检员名单失败")

    def refresh_yesterday():
        try:
            refresh_scope()
            if employee_scope["ids"] is None:
                logging.warning("质检员名单不可用，跳过昨日批次同步")
                return
            refresh(env, runtime, sessions, yesterday(), employee_scope["ids"])
        except Exception:
            logging.exception("读取 P020 已发布的昨日批次失败")

    def refresh_today():
        client = None
        try:
            refresh_scope()
            if employee_scope["ids"] is None:
                logging.warning("质检员名单不可用，跳过当天增量同步")
                return
            day = datetime.now(TZ).date()
            client = httpx.Client(timeout=30)
            result = sync_partial_day(
                sessions, HubReader(env["P020_BASE_URL"], env["P021_SERVICE_TOKEN"], client), day, runtime,
                employee_scope["ids"]
            )
            if any(value in {"ok", "pending", "failed"} for value in result.values()):
                with sessions.begin() as db:
                    dashboard.rebuild_day(db, day)
        except Exception:
            logging.exception("读取 P020 当天已完成时段失败")
        finally:
            if client is not None:
                client.close()

    def run_sku_sync():
        if not sku_sync_lock.acquire(False):
            return {"status": "busy"}
        try:
            return sku_sync.sync(env, sessions)
        except Exception:
            logging.exception("同步 P020 SKU 基础数据失败")
            return {"status": "failed"}
        finally:
            sku_sync_lock.release()

    def start_sku_sync():
        with sku_launch_lock:
            if sku_sync_lock.locked():
                return False
            Thread(target=run_sku_sync, name="p021-sku-sync", daemon=True).start()
            return True

    @asynccontextmanager
    async def lifespan(app):
        scheduler = BackgroundScheduler(timezone=TZ)
        if connected:
            try:
                cached_scope, _ = refresh_employee_scope(env, runtime)
            except httpx.HTTPStatusError as exc:
                logging.warning("中台质检员名单接口返回 HTTP %s，保留现有员工范围", exc.response.status_code)
                cached_scope = None
            except Exception:
                logging.exception("读取中台好春仓质检员名单失败")
                cached_scope = None
            if cached_scope is not None:
                apply_employee_scope(cached_scope)
            else:
                # Keep the existing local scope until the authoritative roster
                # has been fetched once. New synchronization is skipped below.
                affected_days = filter_existing_facts(sessions)
                if affected_days:
                    with sessions.begin() as db:
                        for affected_day in affected_days:
                            dashboard.rebuild_day(db, affected_day)
            if employee_scope["ids"] is not None:
                refresh_recent_missing(env, runtime, sessions, employee_scope["ids"])
        else:
            affected_days = filter_existing_facts(sessions)
            if affected_days:
                with sessions.begin() as db:
                    for affected_day in affected_days:
                        dashboard.rebuild_day(db, affected_day)
        with sessions.begin() as db:
            dashboard.ensure_history(db)
        if connected:
            from datetime import datetime
            scheduler.add_job(refresh_yesterday, "cron", hour=0, minute=7, coalesce=True, max_instances=1)
            scheduler.add_job(refresh_scope, "cron", hour=0, minute=2, coalesce=True, max_instances=1)
            scheduler.add_job(refresh_today, "cron", hour=8, minute=32, coalesce=True, max_instances=1)
            scheduler.add_job(refresh_today, "cron", minute=2, hour="9-20", coalesce=True, max_instances=1)
            scheduler.add_job(refresh_today, "cron", hour=21, minute=2, coalesce=True, max_instances=1)
            scheduler.add_job(run_sku_sync, "cron", hour=3, minute=25, coalesce=True, max_instances=1)
            scheduler.start()
            refresh_yesterday()
            refresh_today()
        try:
            yield
        finally:
            if scheduler.running:
                scheduler.shutdown()

    app = FastAPI(title="三仓质检作业分析", lifespan=lifespan)

    @app.middleware("http")
    async def accept_proxy_subpath(request, call_next):
        """Allow the same built bundle to be opened at /qc-interval/.

        The supplied nginx configuration strips this prefix before proxying,
        while this small compatibility layer also makes direct local checks of
        the subpath behave the same way. Relative frontend API and asset URLs
        therefore work at both the site root and the reverse-proxy prefix.
        """
        prefix = "/qc-interval"
        path = request.scope.get("path", "")
        if path == prefix or path.startswith(prefix + "/"):
            request.scope["path"] = path[len(prefix):] or "/"
        return await call_next(request)

    @app.get("/api/context")
    def context():
        return {"today": dashboard.today(), "yesterday": yesterday(),
                "warehouse_names": {key: report.WAREHOUSES[key] for key in VISIBLE_WAREHOUSES},
                "statuses": STATUSES, "hub_configured": connected, "version": VERSION}

    @app.get("/api/version")
    def application_version():
        return {"project": "P021_Warehouse_QC_Interval_Analysis", "version": VERSION}

    @app.get("/api/sku-sync")
    def sku_sync_status():
        return sku_sync.state(sessions)

    @app.post("/api/sku-sync")
    def sku_sync_start():
        if not connected:
            raise HTTPException(503, "尚未配置 P020 SKU 基础数据接口")
        if not start_sku_sync():
            raise HTTPException(409, "SKU 基础数据正在同步，请稍后查看状态")
        return {"status": "started"}

    @app.get("/api/rules")
    def rules():
        with sessions() as db:
            return version(db.scalar(select(Rule).order_by(Rule.id.desc()).limit(1)))

    @app.put("/api/rules")
    def save_rules(body: RuleEdit):
        try:
            with sessions.begin() as db:
                last = db.scalar(select(Rule).order_by(Rule.id.desc()).limit(1))
                if (last.id if last else 0) != body.base_version:
                    raise HTTPException(409, "标准已更新，请重新加载后编辑")
                effective = local_now()
                if last and effective <= last.effective_at:
                    raise HTTPException(409, "系统时间尚未超过上一版本生效时间，请稍后重试")
                row = Rule(id=body.base_version + 1, effective_at=effective,
                           break_minutes=str(body.break_minutes), entries=[e.model_dump(mode="json") for e in body.entries])
                db.add(row)
                db.flush()
                return version(row)
        except IntegrityError:
            raise HTTPException(409, "另一位使用者刚刚保存了标准，请重新加载") from None

    @app.get("/api/summary")
    def summary(day: date, warehouse: Warehouse | None = None, search: str = ""):
        warehouse = ensure_visible_warehouse(warehouse)
        with sessions() as db:
            return report.summary(db, day, warehouse, search, employee_scope["ids"])

    @app.get("/api/details")
    def details(day: date | None = None, start: date | None = None, end: date | None = None,
                warehouse: Warehouse | None = None, employee: str = "", sku: str = "", employee_name: str = "",
                changed: bool = False, status: str = "", basis: Literal["past", "current"] = "past",
                page: Annotated[int, Query(ge=1)] = 1, size: Annotated[int, Query(ge=1, le=200)] = 50):
        warehouse = ensure_visible_warehouse(warehouse)
        if status and status not in STATUSES:
            raise HTTPException(422, "未知判定状态")
        range_start, range_end = dashboard_range(day, start, end)
        if range_start is None:
            range_start = range_end = day or dashboard.today()
        with sessions() as db:
            result = report.details(db, range_start, range_end, warehouse, employee, sku, changed, status,
                                    basis, page, size, employee_name, employee_scope["ids"])
            result["coverage"] = report.list_coverage(db, range_end)
            result["start"], result["end"] = range_start, range_end
            return result

    @app.get("/api/details/export")
    def details_export(day: date | None = None, start: date | None = None, end: date | None = None,
                       warehouse: Warehouse | None = None, employee: str = "", sku: str = "",
                       employee_name: str = "", changed: bool = False, status: str = "",
                       basis: Literal["past", "current"] = "past"):
        warehouse = ensure_visible_warehouse(warehouse)
        if status and status not in STATUSES:
            raise HTTPException(422, "未知判定状态")
        range_start, range_end = dashboard_range(day, start, end)
        if range_start is None:
            range_start = range_end = day or dashboard.today()
        with sessions() as db:
            content = report.export_details_xlsx(
                db, range_start, range_end, warehouse, employee, sku, changed, status, basis,
                employee_name, employee_scope["ids"]
            )
        filename = quote(f"员工明细_{range_start}_{range_end}.xlsx")
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )

    @app.get("/api/dashboard/summary")
    def dashboard_summary(day: date | None = None, start: date | None = None, end: date | None = None,
                          warehouse: Warehouse | None = None):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        warehouse = ensure_visible_warehouse(warehouse)
        with sessions() as db:
            warehouses = (warehouse,) if warehouse in VISIBLE_WAREHOUSES else VISIBLE_WAREHOUSES
            if range_start is None:
                return dashboard.summary(db, selected, warehouses)
            return dashboard.summary(db, selected, warehouses, start=range_start, end=range_end)

    @app.get("/api/dashboard/employees")
    def dashboard_employees(day: date | None = None, start: date | None = None, end: date | None = None,
                            warehouse: Warehouse | None = None,
                            name: str = "", page: Annotated[int, Query(ge=1)] = 1,
                            size: Annotated[int, Query(ge=1, le=100)] = 20,
                            sort_by: Literal["anomaly_rate", "scans", "normal_rate"] = "scans",
                            sort_order: Literal["asc", "desc"] = "desc"):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        warehouse = ensure_visible_warehouse(warehouse)
        if range_start is None:
            range_start, range_end = selected - timedelta(days=dashboard.TREND_DAYS - 1), selected
        with sessions() as db:
            return dashboard.employee_rows(
                db, range_start, range_end,
                (warehouse,) if warehouse in VISIBLE_WAREHOUSES else VISIBLE_WAREHOUSES, name, page, size, selected,
                sort_by, sort_order
            )

    @app.get("/api/dashboard/employees/{warehouse}/{employee_id}/details")
    def dashboard_employee_details(warehouse: Warehouse, employee_id: str, day: date | None = None,
                                   start: date | None = None, end: date | None = None,
                                   page: Annotated[int, Query(ge=1)] = 1,
                                   size: Annotated[int, Query(ge=1, le=200)] = 50,
                                   include_end: bool = False):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        if range_start is None:
            range_start, range_end = selected - timedelta(days=dashboard.TREND_DAYS - 1), selected if include_end else selected
        with sessions() as db:
            return dashboard.employee_detail_rows(
                db, range_start, range_end,
                warehouse, employee_id, page, size, include_end
            )

    @app.get("/api/dashboard/employees/{warehouse}/{employee_id}/trend")
    def dashboard_employee_trend(warehouse: Warehouse, employee_id: str, day: date | None = None,
                                 start: date | None = None, end: date | None = None):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        if range_start is None:
            range_start, range_end = selected - timedelta(days=dashboard.TREND_DAYS - 1), selected
        with sessions() as db:
            return dashboard.employee_trend(
                db, range_start, range_end, warehouse, employee_id
            )

    @app.get("/api/dashboard/warehouses/trend")
    def dashboard_warehouse_trend(day: date | None = None, start: date | None = None, end: date | None = None,
                                  warehouse: Warehouse | None = None):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        if range_start is None:
            range_start, range_end = selected - timedelta(days=dashboard.TREND_DAYS - 1), selected
        with sessions() as db:
            return dashboard.warehouse_trend(
                db, range_start, range_end,
                (warehouse,) if warehouse in VISIBLE_WAREHOUSES else VISIBLE_WAREHOUSES
            )

    @app.get("/api/dashboard/skus")
    def dashboard_skus(day: date | None = None, start: date | None = None, end: date | None = None,
                       warehouse: Warehouse | None = None,
                       search: str = "", page: Annotated[int, Query(ge=1)] = 1,
                       size: Annotated[int, Query(ge=1, le=100)] = 20,
                       sort_by: Literal["anomaly_rate", "eligible", "normal_rate", "abnormal"] = "anomaly_rate",
                       sort_order: Literal["asc", "desc"] = "desc"):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_end or day or dashboard.today()
        if range_start is None:
            range_start, range_end = selected - timedelta(days=dashboard.TREND_DAYS - 1), selected
        with sessions() as db:
            return dashboard.sku_rows(
                db, range_start, range_end,
                (warehouse,) if warehouse in VISIBLE_WAREHOUSES else VISIBLE_WAREHOUSES, search, page, size, sort_by, sort_order
            )

    @app.get("/api/dashboard/skus/details")
    def dashboard_sku_details(warehouse: Warehouse, sku: Annotated[str, Query(min_length=1, max_length=160)],
                              start: date | None = None, end: date | None = None,
                              page: Annotated[int, Query(ge=1)] = 1,
                              size: Annotated[int, Query(ge=1, le=200)] = 20):
        range_start, range_end = dashboard_range(None, start, end)
        with sessions() as db:
            return dashboard.sku_detail_rows(db, warehouse, sku, page, size, range_start, range_end)

    @app.get("/api/dashboard/alerts")
    def dashboard_alerts(day: date | None = None, start: date | None = None, end: date | None = None,
                         warehouse: Warehouse | None = None):
        range_start, range_end = dashboard_range(day, start, end)
        selected = range_start or day or dashboard.today()
        with sessions() as db:
            query = select(dashboard.DashboardAlert).where(dashboard.DashboardAlert.day == selected)
            if warehouse:
                query = query.where(dashboard.DashboardAlert.warehouse == warehouse)
            rows = db.scalars(query.order_by(dashboard.DashboardAlert.status, dashboard.DashboardAlert.anomaly_rate.desc()))
            return {"day": selected, "start": range_start or selected, "end": range_end or selected,
                    "items": [dashboard.alert_dict(row) for row in rows]}

    dist = ROOT / "web" / "dist"
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        def home():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app
