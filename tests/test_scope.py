from datetime import date
from io import BytesIO

from fastapi.testclient import TestClient

from qc.app import create_app
from qc.db import Fact, database
from qc.sync import EmployeeReader, HubReader, filter_existing_facts


DAY = date(2026, 12, 17)


def evidence(employee_name, employee_id):
    return {
        "employee_name": employee_name,
        "employee_id": employee_id,
        "sku": "SKU-A",
        "sku_name": "样例款",
        "season": "冬季款",
        "method": "全检",
        "scanned_at": "2026-12-17T09:00:00",
        "interval_us": 40_000_000,
        "ambiguous": False,
    }


def test_scope_filters_baixin_and_keeps_only_haochun(tmp_path):
    sessions = database("sqlite:///" + str(tmp_path / "scope.sqlite"))
    with sessions.begin() as db:
        for ordinal, (warehouse, employee_name, employee_id) in enumerate([
            ("puda", "普通普达员工", "P1"),
            ("haochun", "佰新好春员工", "H1"),
            ("haochun", "普通好春员工", "H2"),
        ]):
            fact = evidence(employee_name, employee_id)
            db.add(Fact(day=DAY, warehouse=warehouse, ordinal=ordinal,
                        employee_id=employee_id, employee_name=employee_name,
                        sku="SKU-A", evidence=fact))

    affected = filter_existing_facts(sessions)
    assert affected == {DAY}
    with TestClient(create_app(sessions)) as client:
        details = client.get("/api/details", params={"day": DAY.isoformat()}).json()
        assert details["total"] == 1
        assert details["items"][0]["warehouse"] == "haochun"
        assert details["items"][0]["employee_name"] == "普通好春员工"
        assert client.get("/api/context").json()["warehouse_names"] == {"haochun": "好春仓"}

    sessions.kw["bind"].dispose()


def test_employee_reader_keeps_active_haochun_qc_employees():
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "total": 4,
                "page": 1,
                "page_size": 1000,
                "items": [
                    {"employee_no": "H1", "haochun_id": "HC-1", "warehouse": "haochun", "status": "active", "job": "质检员"},
                    {"employee_no": "H2", "warehouse": "haochun", "status": "active", "job": "质检组长"},
                    {"employee_no": "H3", "warehouse": "haochun", "status": "departed", "job": "质检员"},
                    {"employee_no": "P1", "warehouse": "puda", "status": "active", "job": "质检员"},
                ],
            }

    class Client:
        def get(self, url, headers, params):
            assert url.endswith("/api/v1/employees")
            assert params == {"warehouse": "haochun", "status": "active", "page": 1, "page_size": 1000}
            return Response()

    assert EmployeeReader("https://example.test/api/v1/employees", "dp_test", Client()).read() == {"H1", "HC-1"}


def test_public_hub_reader_adapts_metadata_page_zero():
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "warehouse": "haochun", "date": "2026-12-16", "page": 1,
                "revision": "r1", "status": "ok", "message": "", "total": 1,
                "page_size": 1000, "published": "now", "items": [{"event_id": "e1"}],
            }

    class Client:
        def get(self, url, headers, params):
            assert url.endswith("/api/v1/qc-scans")
            assert params["page_size"] == 1000
            return Response()

    reader = HubReader("https://example.test", "dp_test", Client())
    head = reader.page("haochun", date(2026, 12, 16), 0)
    assert head["page"] == 0 and head["items"] == [] and head["total"] == 1


def test_details_export_returns_excel_for_all_filtered_rows(tmp_path):
    sessions = database("sqlite:///" + str(tmp_path / "export.sqlite"))
    with sessions.begin() as db:
        for ordinal in range(2):
            fact = evidence("普通好春员工", "H2")
            fact["event_id"] = f"E{ordinal}"
            fact["scanned_at"] = f"2026-12-17T09:0{ordinal}:00"
            db.add(Fact(day=DAY, warehouse="haochun", ordinal=ordinal,
                        employee_id="H2", employee_name="普通好春员工", sku="SKU-A", evidence=fact))
    with TestClient(create_app(sessions)) as client:
        response = client.get("/api/details/export", params={"start": DAY.isoformat(), "end": DAY.isoformat()})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        from openpyxl import load_workbook
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        sheet = workbook["员工明细"]
        rows = list(sheet.iter_rows(values_only=True))
        assert rows[0][0] == "作业日期"
        assert len(rows) == 3
    sessions.kw["bind"].dispose()

