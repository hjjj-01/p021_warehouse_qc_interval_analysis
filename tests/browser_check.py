"""Run with Playwright and a built web/dist. The fixture database lives in a temporary folder."""
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import socket
import sys
import threading
from urllib.request import urlopen

import uvicorn
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qc.app import create_app
from qc.db import Batch, Fact, Rule, database
from qc.domain import make_intervals
from qc.sync import yesterday


def main():
    day = yesterday()
    start = datetime.combine(day, time(9))
    with TemporaryDirectory() as folder:
        sessions = database("sqlite:///" + (Path(folder) / "fixture.db").as_posix())
        with sessions.begin() as db:
            db.add(Rule(id=1, effective_at=start.replace(hour=0).isoformat(timespec="microseconds"),
                        break_minutes="15", entries=[{"warehouse":"puda","method":"全检","season":"冬季款",
                                                       "seconds":"40","fast":"25","slow":"50"}]))
            db.add(Batch(day=day, warehouse="puda", revision="fixture", total=24, published=start.isoformat(),
                         checked=start.isoformat(), status="failed", message="隔离测试：缺页"))
            rows = [{"sku":sku,"employee_id":"TEST1","employee_name":"佰新隔离样本员工","scanned_at":
                     (start+timedelta(seconds=i*32)).isoformat(timespec="microseconds"),
                     "event_id":str(i),"sequence":None,"method":"全检","season":"冬季款"}
                    for i,sku in enumerate(["SKU-A","SKU-B"])]
            for number in range(2, 13):
                rows.extend([{**sample, "employee_id": f"T{number:02}", "employee_name": f"佰新样本{number}",
                              "event_id": f"{number}-{i}"} for i, sample in enumerate(rows[:2])])
            for i, row in enumerate(make_intervals(rows)):
                db.add(Fact(day=day, warehouse="puda", ordinal=i, employee_id=row["employee_id"],
                            employee_name=row["employee_name"], sku=row["sku"], evidence=row))
        app = create_app(sessions)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(app,log_level="error",ws="none"))
            thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
            thread.start()
            try:
                url=f"http://127.0.0.1:{port}/"
                from time import sleep
                for _ in range(100):
                    if server.started: break
                    sleep(.05)
                with urlopen(url,timeout=3) as response: assert response.status==200
                with sync_playwright() as p:
                    browser=p.chromium.launch(headless=True)
                    page=browser.new_page(viewport={"width":1350,"height":900})
                    page.set_default_timeout(6000)
                    errors=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    page.on("console",lambda m:errors.append(m.text) if m.type=="error" and "Failed to load resource" not in m.text else None)
                    page.goto(url)
                    tab=lambda label: page.get_by_role("tab",name=label,exact=True)
                    overview=page.locator(".overview-view")
                    detail=page.locator(".detail-view")
                    rules=page.locator(".rules-view")
                    def query(section):
                        section.get_by_role("button",name="查询",exact=True).click()
                    def set_option(section, label, option):
                        section.locator(".el-select__wrapper").filter(has=page.get_by_role("combobox",name=label,exact=True)).click()
                        page.get_by_role("option",name=option,exact=True).click()
                    def visible_text(section,text):
                        return section.get_by_text(text,exact=True).filter(visible=True).first
                    expect(page.get_by_role("heading",name="三仓汇总")).to_be_visible()
                    expect(overview.get_by_text("共 12 条")).to_be_visible()
                    overview.locator(".btn-next").click()
                    expect(overview.locator(".el-pager .is-active")).to_have_text("2")
                    overview.get_by_label("员工姓名").fill("TEST1")
                    overview.get_by_label("员工姓名").press("Enter")
                    expect(overview.get_by_text("共 0 条")).to_be_visible()
                    overview.get_by_label("员工姓名").fill("隔离")
                    overview.get_by_label("员工姓名").press("Enter")
                    expect(overview.get_by_text("共 1 条")).to_be_visible()
                    expect(visible_text(overview,"100.0%")).to_be_visible()
                    overview.get_by_role("button",name="查看采集失败原因").click()
                    expect(overview.get_by_text("隔离测试：缺页",exact=True)).to_be_visible()
                    overview.get_by_role("button",name="查看采集失败原因").click()
                    overview.get_by_role("button",name="判定分布").click()
                    expect(page.locator(".el-popover:visible")).to_contain_text("疑似中断")
                    overview.get_by_role("heading",name="作业概览").click()
                    overview.locator(".vxe-table button:visible").filter(has_text="详情").last.click()
                    expect(detail.get_by_text("共 2 条")).to_be_visible()
                    expect(detail.get_by_label("员工姓名",exact=True)).to_have_value("佰新隔离样本员工")
                    detail.get_by_label("员工姓名").fill("TEST1")
                    query(detail)
                    expect(detail.get_by_text("共 0 条")).to_be_visible()
                    detail.get_by_label("员工姓名").fill("隔离")
                    detail.get_by_label("员工姓名").press("Enter")
                    expect(detail.get_by_text("共 2 条")).to_be_visible()
                    detail.locator(".vxe-table button:visible").filter(has_text="详情").first.click()
                    evidence=page.get_by_role("dialog",name="扫描证据")
                    expect(evidence).to_contain_text("流水 1 · SKU SKU-B")
                    expect(evidence).to_contain_text("30–60 秒")
                    page.keyboard.press("Escape")
                    expect(evidence).not_to_be_visible()
                    tab("标准维护").click()
                    expect(rules.get_by_role("spinbutton")).to_have_count(55)
                    target=rules.get_by_label("普达仓 冬季款 全检 标准秒数",exact=True)
                    target.fill("100")
                    target.press("Tab")
                    tab("员工明细").click()
                    confirm=page.get_by_role("dialog",name="有未保存的标准修改")
                    expect(confirm).to_be_visible()
                    confirm.get_by_role("button",name="继续编辑").click()
                    expect(target).to_have_value("100")
                    tab("员工明细").click()
                    confirm.get_by_role("button",name="放弃修改").click()
                    expect(detail).to_be_visible()
                    tab("标准维护").click()
                    expect(target).to_have_value("40")
                    target.fill("100");target.press("Tab")
                    tab("员工明细").click()
                    confirm.get_by_role("button",name="保存并离开").click()
                    expect(detail).to_be_visible()
                    detail.get_by_text("只看判定变化",exact=True).click()
                    expect(detail.get_by_role("checkbox",name="只看判定变化")).to_be_checked()
                    expect(detail.get_by_text("共 1 条")).to_be_visible()
                    expect(visible_text(detail,"正常")).to_be_visible()
                    expect(visible_text(detail,"偏快")).to_be_visible()
                    detail.get_by_role("button",name="重置",exact=True).click()
                    expect(detail.get_by_text("共 24 条")).to_be_visible()
                    detail.locator(".btn-next").click()
                    expect(detail.locator(".el-pager .is-active")).to_have_text("2")
                    detail.get_by_label("SKU",exact=True).fill("absent")
                    query(detail)
                    expect(visible_text(detail,"暂无符合条件的扫描记录")).to_be_visible()
                    detail.get_by_role("button",name="重置",exact=True).click()
                    tab("三仓汇总").click()
                    expect(overview.get_by_label("员工姓名")).to_have_value("隔离")
                    overview.get_by_text("当前标准",exact=True).click()
                    expect(visible_text(overview,"0.0%")).to_be_visible()
                    set_option(overview,"仓库","雅艺仓")
                    query(overview)
                    expect(overview.get_by_text("共 0 条")).to_be_visible()
                    overview.get_by_role("button",name="重置",exact=True).click()
                    expect(overview.get_by_text("共 12 条")).to_be_visible()
                    def fail(route):
                        route.fulfill(status=503, content_type="application/json",body='{"detail":"test-unavailable"}')
                    page.route("**/api/summary?*",fail)
                    query(overview)
                    expect(overview.get_by_text("test-unavailable")).to_be_visible()
                    page.unroute("**/api/summary?*",fail)
                    overview.get_by_role("button",name="重试",exact=True).click()
                    expect(overview.get_by_text("共 12 条")).to_be_visible()
                    for width in [375,390,600,719,720,721,1149,1150,1151,1280,1440,1920,2560]:
                        page.set_viewport_size({"width":width,"height":900})
                        page.wait_for_function("""() => { const h=document.querySelector('.overview-view .grid-host'); const t=h.querySelector('.vxe-table'); return h.clientHeight>0 && Math.abs(h.clientHeight-t.offsetHeight)<=2 }""",timeout=4000)
                        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),width
                        host=overview.locator(".grid-host").bounding_box()
                        table=overview.locator(".vxe-table").bounding_box()
                        pager=overview.locator(".el-pagination").bounding_box()
                        assert host["height"]>0 and abs(host["height"]-table["height"])<=2,(width,host,table)
                        assert pager["y"]+pager["height"]<=901,(width,pager)
                    page.set_viewport_size({"width":390,"height":650})
                    tab("员工明细").click()
                    detail.get_by_role("button",name="更多筛选").click()
                    expect(detail.get_by_label("SKU",exact=True)).to_be_visible()
                    detail.get_by_role("button",name="收起筛选").click()
                    assert detail.locator(".vxe-table").evaluate("e=>e.classList.contains('is--scroll-x') && e.classList.contains('is--virtual-y')")
                    assert detail.locator(".vxe-table").evaluate("e=>e.classList.contains('is--scroll-y') && e.classList.contains('is--virtual-x')")
                    section=overview
                    page.set_viewport_size({"width":1440,"height":900})
                    tab("三仓汇总").click()
                    section.get_by_label("作业日期").click()
                    expect(page.locator(".el-picker-panel:visible")).to_be_visible()
                    page.keyboard.press("Escape")
                    section.get_by_role("button", name="收起",exact=True).click()
                    expect(section.locator(".warehouse-grid")).to_have_count(0)
                    section.get_by_role("button", name="展开",exact=True).click()
                    section.get_by_role("button", name="扫描明细").click()
                    expect(detail.get_by_text("共 24 条")).to_be_visible()
                    detail.locator(".el-pagination .el-select__wrapper").click()
                    page.get_by_role("option",name="20条/页",exact=True).click()
                    expect(detail.get_by_text("20条/页",exact=True).filter(visible=True).first).to_be_visible()
                    tab("标准维护").click()
                    cell=rules.get_by_label("普达仓 夏季款 全检 标准秒数",exact=True)
                    cell.fill("40"); cell.press("Tab")
                    rules.get_by_role("button",name="保存新版本").click()
                    expect(rules.get_by_text("普达仓 · 夏季款 · 全检 请填写完整有效的标准秒数和两个容差。")).to_be_visible()
                    for label in ["允许快 %","允许慢 %"]:
                        cell=rules.get_by_label("普达仓 夏季款 全检 "+label,exact=True)
                        cell.fill("10"); cell.press("Tab")
                    rules.get_by_role("button",name="保存新版本").click()
                    expect(rules.get_by_text("v3",exact=True)).to_be_visible()
                    assert rules.locator(".grid-host").bounding_box()["height"]>0
                    assert errors==[],errors
                    browser.close()
                print("Browser passed: overview, drill-down, rule save, comparison, filtering and mobile layout")
            finally:
                server.should_exit=True
                thread.join(10)
                sessions.kw["bind"].dispose()


if __name__=="__main__":
    main()
