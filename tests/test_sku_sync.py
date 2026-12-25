from datetime import date

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from qc.db import Base, Fact, Rule, SkuCatalog, SkuSyncState
from qc.sku_sync import Reader, sync


def client_for(payloads):
    def handler(request):
        page = int(request.url.params["page"])
        assert request.url.params["page_size"] == "1000"
        return httpx.Response(200, json=payloads[page])
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_reader_normalizes_current_sku_attributes():
    client = client_for({1: {"total": 2, "page": 1, "page_size": 1000,
                            "collected_at": "2026-12-23T03:25:00Z", "items": [
                                {"sku_code": "TS142BKL", "sku_name": "TS142 黑 L", "season": "夏季", "inspect_type": "H"},
                                {"sku_code": "TS142BKM", "sku_name": "TS142 黑 M", "season": "四季款", "inspect_type": "A"},
                            ]}})
    rows, collected_at = Reader("https://example.test", "dp_test", client).read()
    assert collected_at == "2026-12-23T03:25:00Z"
    assert rows == [
        {"sku_code": "TS142BKL", "sku_name": "TS142 黑 L", "season": "夏季款", "method": "半检"},
        {"sku_code": "TS142BKM", "sku_name": "TS142 黑 M", "season": "四季款", "method": "全检"},
    ]


def test_sync_rewrites_historical_facts_and_rebuilds_dashboard(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "qc.sqlite3"))
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions.begin() as db:
        db.add(Rule(id=1, effective_at="2026-12-01T00:00:00.000000", break_minutes="15", entries=[
            {"warehouse": "haochun", "season": "夏季款", "method": "半检", "seconds": "40", "fast": 25, "slow": 50},
        ]))
        db.add(Fact(day=date(2026, 12, 22), warehouse="haochun", ordinal=0, employee_id="E1",
                    employee_name="员工", sku="TS142BKL", evidence={
                        "employee_id": "E1", "employee_name": "员工", "sku": "TS142BKL", "sku_name": "旧名称",
                        "season": "四季款", "sku_season": "夏四季", "method": "全检", "scanned_at": "2026-12-22T09:00:00",
                        "next_at": None, "interval_us": None, "sequence": None, "ambiguous": False,
                        "missing_end": True, "incomplete": False,
                    }))
    client = client_for({1: {"total": 1, "page": 1, "page_size": 1000, "collected_at": "2026-12-23T03:25:00Z",
                            "items": [{"sku_code": "TS142BKL", "sku_name": "TS142 黑 L", "season": "夏季",
                                       "inspect_type": "H"}]}})
    result = sync({"P020_BASE_URL": "https://example.test", "P021_SERVICE_TOKEN": "dp_test"}, sessions, client)
    with sessions() as db:
        fact = db.scalar(select(Fact))
        assert fact.evidence["season"] == "夏季款"
        assert fact.evidence["method"] == "半检"
        assert fact.evidence["sku_name"] == "TS142 黑 L"
        assert db.get(SkuCatalog, "TS142BKL").season == "夏季款"
        assert db.get(SkuSyncState, 1).status == "ok"
    assert result["days"] == 1
    engine.dispose()
