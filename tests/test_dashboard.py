from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from qc import dashboard
from qc.app import create_app
from qc.db import Batch, Fact, Rule, database
from qc.domain import make_intervals
from qc.sync import import_partial_partition


DAY = date(2026, 12, 16)


def build_sessions(tmp_path):
    sessions = database("sqlite:///" + str(tmp_path / "dashboard.sqlite"))
    with sessions.begin() as db:
        db.add(Rule(
            id=1, effective_at="2020-01-01T00:00:00.000000", break_minutes="15",
            entries=[{"warehouse": "puda", "season": "冬季款", "method": "全检",
                      "seconds": "40", "fast": 25, "slow": 50}],
        ))
        for offset in range(1, 8):
            day = DAY - timedelta(days=offset)
            add_employee(db, day, "E1", "张三", step=40)
        add_employee(db, DAY, "E1", "张三", step=10)
        for day in [DAY - timedelta(days=i) for i in range(1, 8)] + [DAY]:
            db.add(Batch(day=day, warehouse="puda", revision=f"r-{day}", total=120,
                         published="", checked="", status="ok", message=""))
            dashboard.rebuild_day(db, day)
    return sessions


def add_employee(db, day, employee_id, employee_name, step):
    start = datetime.combine(day, datetime.min.time()).replace(hour=9)
    rows = [{
        "event_id": f"{day}-{index}",
        "employee_id": employee_id,
        "employee_name": employee_name if "佰新" in employee_name else "佰新" + employee_name,
        "sku": "SKU-A",
        "sku_name": "样例棉服",
        "season": "冬季款",
        "method": "全检",
        "scanned_at": (start + timedelta(seconds=index * step)).isoformat(),
        "sequence": None,
    } for index in range(120)]
    for ordinal, fact in enumerate(make_intervals(rows)):
        db.add(Fact(day=day, warehouse="puda", ordinal=ordinal, employee_id=employee_id,
                    employee_name=fact["employee_name"], sku="SKU-A", evidence=fact))


def test_dashboard_metrics_alerts_and_trend(tmp_path):
    sessions = build_sessions(tmp_path)
    client = TestClient(create_app(sessions))
    try:
        summary = client.get("/api/dashboard/summary", params={"day": DAY}).json()
        assert summary["metric"]["scans"] == 120
        assert summary["metric"]["eligible"] == 119
        assert summary["metric"]["anomaly_rate"] == 100

        alerts = client.get("/api/dashboard/alerts", params={"day": DAY}).json()["items"]
        assert len(alerts) == 1
        assert alerts[0]["status"] == "active"
        assert alerts[0]["anomaly_rate"] == "100.00"

        people = client.get("/api/dashboard/employees", params={"day": DAY}).json()
        assert people["total"] == 1
        assert people["items"][0]["alert"] is True
        assert people["items"][0]["trend"]["direction"] in {"declining", "stable"}

        trend = client.get("/api/dashboard/employees/puda/E1/trend", params={"day": DAY}).json()
        assert 0 < len(trend["series"]) <= 30
        assert trend["series"] == sorted(trend["series"], key=lambda row: row["day"])
        assert trend["series"][-1]["normal_rate"] == 100

        details = client.get(
            "/api/dashboard/employees/puda/E1/details",
            params={"day": DAY, "page": 1, "size": 1, "include_end": "true"},
        ).json()
        assert details["items"][0]["normal_low_seconds"] == 30
        assert details["items"][0]["normal_high_seconds"] == 60

        skus = client.get("/api/dashboard/skus", params={"day": DAY}).json()
        assert skus["total"] == 1
        assert skus["items"][0]["sku_name"] == "样例棉服"
        assert skus["items"][0]["overall_direction"] == "无偏快偏慢"
        sku_details = client.get(
            "/api/dashboard/skus/details",
            params={"warehouse": "puda", "sku": "SKU-A", "page": 1, "size": 20},
        ).json()
        assert sku_details["total"] == 8 * 120
        assert len(sku_details["items"]) == 20
        assert sku_details["start"] == (DAY - timedelta(days=7)).isoformat()
        assert sku_details["end"] == DAY.isoformat()
    finally:
        client.close()
        sessions.kw["bind"].dispose()


def test_proxy_subpath_uses_same_app_routes(tmp_path):
    sessions = build_sessions(tmp_path)
    client = TestClient(create_app(sessions))
    try:
        root = client.get("/api/context")
        subpath = client.get("/qc-interval/api/context")
        page = client.get("/qc-interval/")
        assert root.status_code == subpath.status_code == 200
        assert root.json() == subpath.json()
        assert page.status_code == 200 and "质检作业分析" in page.text
    finally:
        client.close()
        sessions.kw["bind"].dispose()


def test_partial_failed_batch_keeps_completed_records(tmp_path):
    sessions = database("sqlite:///" + str(tmp_path / "partial.sqlite"))

    class Reader:
        def page(self, warehouse, day, page, revision="", partial=False, snapshot=""):
            if page == 0:
                return {"warehouse": warehouse, "date": day.isoformat(), "page": 0,
                        "revision": "", "snapshot": "s", "page_size": 1000, "total": 1,
                        "items": [], "status": "failed", "message": "后续时段失败",
                        "attempted": "now", "published": None}
            return {"warehouse": warehouse, "date": day.isoformat(), "page": page,
                    "revision": "", "snapshot": "s", "page_size": 1000, "total": 1,
                    "items": [{"event_id": str(page), "employee_id": "E1", "employee_name": "佰新员工",
                               "sku": "SKU", "scanned_at": "2026-12-16T09:00:00", "sequence": None}],
                    "status": "failed", "message": "后续时段失败", "attempted": "now", "published": None}

    result = import_partial_partition(sessions, Reader(), date(2026, 12, 16), "puda")
    assert result == "failed"
    with sessions() as db:
        assert db.query(Fact).count() == 1
        assert db.get(Batch, (date(2026, 12, 16), "puda")).status == "failed"
    sessions.kw["bind"].dispose()


def test_sku_direction_uses_seventy_five_percent_gap():
    assert dashboard._sku_direction(175, 100) == "整体偏快"
    assert dashboard._sku_direction(100, 175) == "整体偏慢"
    assert dashboard._sku_direction(174, 100) == "有快有慢"
    assert dashboard._sku_direction(100, 174) == "有快有慢"
    assert dashboard._sku_direction(0, 0) == "无偏快偏慢"
