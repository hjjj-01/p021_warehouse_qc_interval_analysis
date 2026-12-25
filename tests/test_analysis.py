"""Exercise the actual hub reader and both applications against isolated databases and exports."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from qc import app as analysis
from qc.db import Base, Rule, database
from qc.domain import WAREHOUSES, make_intervals
from qc.sync import HubReader, import_partition, sync_day

HUB = Path(__file__).resolve().parents[2] / "P020_Data_Platform"
sys.path.insert(0, str(HUB))
from platform_api import qc_scans
from platform_api.cli import initialize_platform
from platform_api.config import Settings
from platform_api.main import create_app as create_hub

DAY = date(2020, 1, 2)
TOKEN = "isolated-test-reader-token-at-least-32-characters"


def event(identity, seconds, sku="A", employee="E1", seq=None):
    start = datetime.combine(DAY, datetime.min.time()).replace(hour=9)
    return {"event_id": str(identity), "scanned_at": (start + timedelta(seconds=seconds)).isoformat(),
            "sku": sku, "employee_id": employee, "employee_name": "佰新隔离样本员工", "sequence": seq}


def export(root, wh, name, rows):
    folder = root / DAY.isoformat() / wh
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ".json")
    meta = {"warehouse": wh, "date": DAY.isoformat(), "complete": True, "batch_id": "export-1",
            "rows": rows, "total": len(rows)}
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    return path


def seed(root, rows, wh="puda"):
    export(root, wh, "seasons", [{"sku":"A","season":"冬季款"},{"sku":"B","season":"夏季款"}])
    export(root, wh, "methods", [{"sku":"A","method":"全检"},{"sku":"B","method":"半检"}])
    export(root, wh, "scans", rows)


@pytest.fixture
def stack(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "hub.sqlite"))
    initialize_platform(engine)
    hub_sessions = sessionmaker(engine)
    cfg = Settings({"DP_QC_FEED_DIR": str(tmp_path), "P021_SERVICE_TOKEN": TOKEN}, tmp_path)
    driver = qc_scans.Driver(cfg, hub_sessions)
    sessions = database("sqlite:///" + str(tmp_path / "analysis.sqlite"))
    for wh in WAREHOUSES:
        seed(tmp_path, [], wh)
    with TestClient(create_hub(cfg, engine)) as hub, TestClient(analysis.create_app(sessions)) as client:
        reader = HubReader("http://testserver", TOKEN, hub)
        yield tmp_path, driver, hub, reader, sessions, client
    engine.dispose()
    sessions.kw["bind"].dispose()


def collect(stack):
    root, driver, _, reader, sessions, _ = stack
    result = driver.execute("manual", qc_scans.Window(DAY), "isolated")
    return result, sync_day(sessions, reader, DAY, root)


def entry(wh="puda", season="冬季款", method="全检", seconds=40):
    return {"warehouse":wh,"season":season,"method":method,"seconds":seconds,"fast":25,"slow":50}


def set_rules(client, entries, base=0, cutoff=15):
    return client.put("/api/rules",json={"entries":entries,"base_version":base,"break_minutes":cutoff})


def details(client, **params):
    res = client.get("/api/details",params={"day":str(DAY), **params})
    assert res.status_code == 200
    return res.json()


def test_handoff_and_comparison(stack, monkeypatch):
    root, _, _, _, _, client = stack
    seed(root,[event("1",0),event("2",30,"B"),event("3",32),event("4",92),event("4",92),
               event("5",153),event("6",1053),event("7",1054,employee="E2")])
    seed(root,[event("1",0),event("2",30)],"haochun")
    hist=[entry(),entry(season="夏季款",method="半检",seconds=10),entry("haochun",seconds=100)]
    monkeypatch.setattr(analysis,"local_now",lambda:"2019-12-31T00:00:00.000000")
    assert set_rules(client,hist).status_code==200
    _,states=collect(stack)
    assert states == {"puda": "ok", "haochun": "ok"}
    rows=details(client,warehouse="puda",employee="E1")["items"]
    assert [r["past"]["status"] for r in rows]==["正常","偏快","正常","偏慢","疑似中断","缺少结束依据"]
    assert rows[0]["next_sku"]=="B" and rows[1]["method"]=="半检"
    assert [float(r["interval"]) for r in details(client,warehouse="puda",sku="A")["items"] if r["interval"] is not None]==[30,60,61,900]
    assert details(client,warehouse="haochun")["items"][0]["past"]["status"]=="偏快"
    assert details(client,employee="E2")["items"][0]["next_at"] is None
    monkeypatch.setattr(analysis,"local_now",lambda:"2020-02-01T00:00:00.000000")
    assert set_rules(client,[entry(seconds=100)],1,10).status_code==200
    changed=details(client,warehouse="puda",changed=True)["items"]
    assert changed[0]["past"]["status"]=="正常" and changed[0]["current"]["status"]=="偏快"
    assert changed[0]["past"]["version"]==1 and changed[0]["current"]["version"]==2
    s=client.get("/api/summary",params={"day":str(DAY)}).json()
    assert s["warehouses"]["puda"]["scans"]==7 and s["warehouses"]["puda"]["past"]["正常"]==2
    assert s["warehouses"]["yayi"]["scans"] == 0
    assert {c["warehouse"] for c in s["coverage"] if c["revision"]} == {"puda", "haochun"}


def test_sync_skips_yayi_even_when_an_updated_batch_exists(stack, monkeypatch):
    root, driver, _, reader, sessions, client = stack
    seed(root, [event("original", 0)], "yayi")
    driver.execute("manual", qc_scans.Window(DAY), "previous")
    import_partition(sessions, reader, DAY, "yayi")
    before = details(client, warehouse="yayi")
    seed(root, [event("replacement", 10)], "yayi")
    driver.execute("manual", qc_scans.Window(DAY), "updated")

    requests = []
    read_page = reader.page
    def track(warehouse, *args):
        requests.append(warehouse)
        return read_page(warehouse, *args)

    monkeypatch.setattr(reader, "page", track)
    assert sync_day(sessions, reader, DAY, root) == {"puda": "ok", "haochun": "ok"}
    assert set(requests) == {"puda", "haochun"}
    after = details(client, warehouse="yayi")
    assert after["items"] == before["items"] and after["items"][0]["event_id"] == "original"
    original = next(c for c in before["coverage"] if c["warehouse"] == "yayi")
    assert not original["sync_enabled"]
    assert original == next(c for c in after["coverage"] if c["warehouse"] == "yayi")


def test_search_by_employee_name(stack):
    root, _, _, _, _, client = stack
    seed(root, [{**event(i, i, employee=identity), "employee_name": name}
                for i, (identity, name) in enumerate([
                    ("E1", "佰新李小明"), ("E2", "佰新李小明"), ("李小明-ID", "佰新王芳"), ("E4", "佰新李%_")])])
    collect(stack)
    matches = details(client, employee_name=" 小明 ")
    assert {row["employee_id"] for row in matches["items"]} == {"E1", "E2"}
    assert details(client, employee_name="E1")["total"] == 0
    assert details(client, employee_name="%_")["total"] == 1
    assert details(client, employee="E2")["total"] == 1
    res = client.get("/api/summary", params={"day": str(DAY), "search": "小明"})
    assert {p["employee_id"] for p in res.json()["employees"]} == {"E1", "E2"}


def test_sync_filters_non_baixin_records(stack):
    root, _, _, _, _, client = stack
    seed(root, [event("1", 0), {**event("2", 30), "employee_name": "外部员工"},
                {**event("3", 60), "employee_name": "佰新员工"}])
    collect(stack)
    result = details(client)
    assert result["total"] == 2
    assert {row["employee_name"] for row in result["items"]} == {"佰新隔离样本员工", "佰新员工"}


def test_missing_and_first_version(stack):
    root,_,_,_,_,client=stack
    seed(root,[event("1",0,"unknown"),event("2",10)])
    collect(stack)
    assert details(client,changed=True)["total"]==0
    assert set_rules(client,[entry()]).status_code==200
    result=details(client)["items"][0]
    assert result["past"]["status"]=="当时无标准" and result["current"]["status"]=="资料不全"
    assert "款型" in result["current"]["reason"] and "检验方式" in result["current"]["reason"]
    assert set_rules(client,[entry()],0).status_code==409
    assert set_rules(client,[entry(),entry()],1).status_code==422
    assert set_rules(client,[{**entry(),"fast":101}],1).status_code==422
    assert set_rules(client,[],1,0).status_code==422


def test_incomplete_reimport_and_paging(stack):
    root,_,hub,reader,sessions,client=stack
    rows=[event(i,i/10) for i in range(1007)]
    seed(root,rows)
    collect(stack)
    q={"warehouse":"puda","day":str(DAY)}
    assert hub.get("/api/internal/qc-scans",params=q).status_code==401
    assert hub.get("/api/internal/qc-scans",params=q,headers={"Authorization":"Bearer wrong"}).status_code==401
    head=reader.page("puda",DAY,0)
    assert head["page_size"] == 1000 and head["items"] == []
    revision=head["revision"]
    first=reader.page("puda",DAY,1,revision)["items"]
    last=reader.page("puda",DAY,2,revision)["items"]
    assert len(first) == 1000 and len(last) == 7
    assert [row["event_id"] for row in first + last] == [row["event_id"] for row in rows]
    assert reader.page("puda",DAY,3,revision)["items"] == []
    legacy=hub.get("/api/internal/qc-scans",params={**q,"page":2,"revision":revision},
                   headers={"Authorization":"Bearer "+TOKEN}).json()
    assert legacy["page_size"] == 500 and legacy["items"] == first[500:]
    assert details(client,page=2,size=3)["items"][0]["event_id"]=="3"
    path=export(root,"puda","scans",[])
    raw=json.loads(path.read_text(encoding="utf8"))
    raw["total"]=10
    path.write_text(json.dumps(raw),encoding="utf8")
    result,states=collect(stack)
    assert result["status"]=="failed" and states["puda"]=="failed"
    snapshot=details(client)
    assert snapshot["total"]==len(rows) and snapshot["coverage"][0]["revision"]==revision
    seed(root,rows[:2])
    stack[1].execute("manual",qc_scans.Window(DAY),"test")
    assert hub.get("/api/internal/qc-scans",params={**q,"revision":revision,"page":1},
                   headers={"Authorization":"Bearer "+TOKEN}).status_code==409

    class MissingPage:
        def page(self,*args):
            data=reader.page(*args)
            if args[2]>0:
                data["items"]=[]
            return data

    assert sync_day(sessions,MissingPage(),DAY,root)["puda"]=="failed"
    assert details(client)["total"]==len(rows)
    assert collect(stack)[1]["puda"]=="ok" and details(client)["total"]==2
    seed(root,[])
    collect(stack)
    assert details(client)["total"]==0


def test_dimension_versions_and_inconsistent_inputs(tmp_path):
    from platform_api.qc_scans import FeedError
    seed(tmp_path,[event("a",0),event("b",30)])
    folder=tmp_path/DAY.isoformat()/"puda"
    export(tmp_path,"puda","methods",[{"sku":"A","method":"全检"},{"sku":"A","method":"半检",
                                     "valid_from":"2020-01-02T09:00:30+08:00"}])
    assert [r["method"] for r in qc_scans.collect(folder,DAY,"puda")]==["全检","半检"]
    export(tmp_path,"puda","scans",[event("a",0),event("a",40)])
    with pytest.raises(FeedError,match="冲突"): qc_scans.collect(folder,DAY,"puda")
    export(tmp_path,"puda","scans",[event("bad",86400)])
    with pytest.raises(FeedError,match="作业日"): qc_scans.collect(folder,DAY,"puda")
    path=export(tmp_path,"puda","scans",[])
    data=json.loads(path.read_text(encoding="utf8"))
    data["batch_id"]="other"
    path.write_text(json.dumps(data))
    with pytest.raises(FeedError,match="批号"): qc_scans.collect(folder,DAY,"puda")


def test_same_time_order_and_precision():
    tied=[event("before",0),event("2",0.5),event("1",0.5),event("after",1.125)]
    facts=list(make_intervals(tied))
    assert facts[0]["interval_us"]==500000 and facts[0]["next_event_id"] is None
    assert facts[1]["ambiguous"] and facts[2]["ambiguous"]
    for row in tied:
        if row["event_id"] in ("1","2"):
            row["sequence"]=3-int(row["event_id"])
    facts=list(make_intervals(tied))
    assert facts[0]["next_event_id"]=="2" and facts[1]["interval_us"]==0 and facts[2]["interval_us"]==625000



def test_registered_job_collects_and_uses_its_own_switch(stack):
    from platform_api.jobs import DatabaseMutex, JobManager
    from platform_api.models import Job, JobRun

    root, driver, _, _, _, _ = stack
    cfg = driver.cfg
    jobs = JobManager(cfg, driver.sessions, DatabaseMutex(driver.sessions.kw["bind"]), {driver.key:driver})
    assert not jobs.can_schedule(driver.key)
    cfg.values["DP_QC_SCHEDULER_ENABLED"] = "true"
    assert jobs.can_schedule(driver.key) and not cfg.scheduler_enabled
    with driver.sessions() as db:
        job = db.scalar(select(Job).where(Job.driver_key == driver.key))
        assert job.cron == qc_scans.CRON and not job.enabled
        job_id = job.id
    jobs.save(driver.key, driver.title, job.cron, True)
    jobs.start_scheduler()
    assert jobs.scheduler.get_job(job_id) is not None
    run_id = jobs.start(job_id, "manual", actor="test", target=qc_scans.Window(DAY))
    jobs.shutdown()
    with driver.sessions() as db:
        assert db.get(JobRun,run_id).status == "success"
    with pytest.raises(ValueError,match="已结束"):
        driver.resolve_target(qc_scans.Window(datetime.now(qc_scans.TZ).date()))


def test_cutoff_versions_and_warehouse_day_isolation(stack,monkeypatch):
    root, _, _, _, _, client = stack
    seed(root,[event("1",0),event("2",600)])
    collect(stack)
    monkeypatch.setattr(analysis,"local_now",lambda:"2019-01-01T00:00:00.000000")
    assert set_rules(client,[entry()],cutoff=20).status_code==200
    monkeypatch.setattr(analysis,"local_now",lambda:"2020-02-01T00:00:00.000000")
    assert set_rules(client,[entry()],base=1,cutoff=10).status_code==200
    row=details(client,changed=True)["items"][0]
    assert row["past"]["status"]=="偏慢" and row["current"]["status"]=="疑似中断"
    other=client.get("/api/details",params={"day":(DAY+timedelta(days=1)).isoformat()}).json()
    assert other["items"]==[] and all(c["status"]=="pending" for c in other["coverage"])


def test_mysql_ddl():
    for tbl in [*Base.metadata.sorted_tables,qc_scans.Partition.__table__,qc_scans.ScanChunk.__table__]:
        assert "CREATE TABLE" in str(CreateTable(tbl).compile(dialect=mysql.dialect()))
