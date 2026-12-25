from decimal import Decimal
from io import BytesIO

from sqlalchemy import select

from .db import Batch, Fact, Rule
from .domain import STATUSES, SYNC_WAREHOUSES, VISIBLE_WAREHOUSES, WAREHOUSES, RuleBook


def bucket():
    return {"scans": 0, "changed": 0, "past": dict.fromkeys(STATUSES, 0), "current": dict.fromkeys(STATUSES, 0)}


def changed_verdict(past, current):
    return past["version"] != current["version"] and past["status"] != current["status"]


def add(count, past, current):
    count["scans"] += 1
    count["changed"] += changed_verdict(past, current)
    count["past"][past["status"]] += 1
    count["current"][current["status"]] += 1


def book(db):
    return RuleBook(db.scalars(select(Rule).order_by(Rule.id)))


def list_coverage(db, day):
    parts = {part.warehouse: part for part in db.scalars(select(Batch).where(Batch.day == day))}
    result = []
    for warehouse in VISIBLE_WAREHOUSES:
        label = WAREHOUSES[warehouse]
        part = parts.get(warehouse)
        result.append({"warehouse": warehouse, "name": label, "status": part.status if part else "pending",
                       "sync_enabled": warehouse in SYNC_WAREHOUSES,
                       "revision": part.revision if part else None, "message": part.message if part else "",
                       "published": part.published if part else None, "checked": part.checked if part else None})
    return result


def facts(db, day=None, warehouse=None, employee="", sku="", search="", start=None, end=None,
          employee_ids=None):
    start = start or day
    end = end or day or start
    query = select(Fact.warehouse, Fact.evidence).where(Fact.day.between(start, end))
    query = query.where(Fact.warehouse.in_(VISIBLE_WAREHOUSES))
    if warehouse:
        query = query.where(Fact.warehouse == warehouse)
    if employee:
        query = query.where(Fact.employee_id == employee)
    if employee_ids is not None:
        query = query.where(Fact.employee_id.in_(employee_ids))
    if sku:
        query = query.where(Fact.sku == sku)
    search = search.strip()
    if search:
        query = query.where(Fact.employee_name.icontains(search, autoescape=True))
    return db.execute(query.order_by(Fact.warehouse, Fact.ordinal).execution_options(yield_per=500))


def summary(db, day, warehouse, search, employee_ids=None):
    coverage = list_coverage(db, day)
    selected_warehouse = warehouse if warehouse in VISIBLE_WAREHOUSES else None
    by_warehouse = {w: bucket() for w in VISIBLE_WAREHOUSES
                    if not selected_warehouse or w == selected_warehouse}
    employees = {}
    rules = book(db)
    for wh, fact in facts(db, day, warehouse, search=search, employee_ids=employee_ids):
        old, new = rules.both(fact, wh)
        person = (wh, fact["employee_id"])
        if person not in employees:
            employees[person] = {**bucket(), "warehouse": wh, "employee_id": person[1],
                                 "name": fact["employee_name"] or person[1], "employee_name": fact["employee_name"]}
        for item in (by_warehouse[wh], employees[person]):
            add(item, old, new)
    return {"coverage": coverage, "warehouses": by_warehouse, "employees": list(employees.values())}


def details(db, start, end, warehouse, employee, sku, changed, status, basis, page, size,
            employee_name="", employee_ids=None):
    rules = book(db)
    items, total = [], 0
    for wh, fact in facts(db, warehouse=warehouse, employee=employee, sku=sku,
                          search=employee_name, start=start, end=end, employee_ids=employee_ids):
        old, new = rules.both(fact, wh)
        if changed and not changed_verdict(old, new):
            continue
        if status and (old if basis == "past" else new)["status"] != status:
            continue
        if (page - 1) * size <= total < page * size:
            us = fact["interval_us"]
            items.append({**fact, "warehouse": wh, "past": old, "current": new,
                          "interval": Decimal(us) / 1000000 if us is not None else None})
        total += 1
    return {"items": items, "total": total, "page": page, "size": size}


def export_details_xlsx(db, start, end, warehouse, employee, sku, changed, status, basis,
                        employee_name="", employee_ids=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    rules = book(db)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "员工明细"
    headers = [
        "作业日期", "员工", "员工编号", "仓库", "SKU", "SKU中文名称", "款型", "检验方式",
        "本次扫描", "下次扫描", "间隔（秒）", "当时判定", "当时正常区间",
        "当前判定", "当前正常区间", "当前判定原因",
    ]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="409EFF")
    for wh, fact in facts(db, warehouse=warehouse, employee=employee, sku=sku,
                          search=employee_name, start=start, end=end, employee_ids=employee_ids):
        old, current = rules.both(fact, wh)
        if changed and not changed_verdict(old, current):
            continue
        if status and (old if basis == "past" else current)["status"] != status:
            continue
        interval_us = fact.get("interval_us")
        interval = Decimal(interval_us) / 1_000_000 if interval_us is not None else None
        sheet.append([
            fact.get("scanned_at", "")[:10], fact.get("employee_name") or fact.get("employee_id"),
            fact.get("employee_id"), WAREHOUSES.get(wh, wh), fact.get("sku"), fact.get("sku_name") or "",
            fact.get("season") or "", fact.get("method") or "", fact.get("scanned_at") or "",
            fact.get("next_at") or "", float(interval) if interval is not None else None,
            _export_status(old["status"]), _normal_range(old), _export_status(current["status"]),
            _normal_range(current), current.get("reason") or "",
        ])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = [12, 14, 18, 10, 16, 28, 12, 12, 22, 22, 12, 16, 18, 16, 18, 28]
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _export_status(status):
    return "扫码时间相同" if status == "同刻顺序待核实" else status


def _normal_range(result):
    if result.get("low") is None or result.get("high") is None:
        return "—"
    return f"{result['low']}–{result['high']} 秒"
