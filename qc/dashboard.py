from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import isfinite

from sqlalchemy import delete, func, or_, select

from .db import Batch, DashboardAlert, DashboardDaily, Fact, Rule
from .domain import RuleBook, STATUSES, SYNC_WAREHOUSES, TZ, VISIBLE_WAREHOUSES, WAREHOUSES, is_excluded_employee

ALERT_MIN_ELIGIBLE = 100
ALERT_RATE = Decimal("0.50")
TREND_DAYS = 30
ALERT_RETENTION_DAYS = 90
ABNORMAL = ("偏快", "偏慢", "疑似中断")
SKU_DIRECTION_RATIO_NUMERATOR = 7
SKU_DIRECTION_RATIO_DENOMINATOR = 4


def today():
    return datetime.now(TZ).date()


def complete_days(db, end):
    rows = db.execute(
        select(Batch.day, Batch.warehouse)
        .where(Batch.day <= end, Batch.revision.is_not(None), Batch.status == "ok")
    )
    return {(day, warehouse) for day, warehouse in rows}


def _bucket():
    return {
        "scans": 0, "eligible": 0, "normal": 0, "fast": 0, "slow": 0,
        "interrupted": 0, "ambiguous": 0, "missing_end": 0, "incomplete": 0,
        "no_standard": 0,
    }


def _add_status(bucket, status):
    bucket["scans"] += 1
    if status == "正常":
        bucket["eligible"] += 1
        bucket["normal"] += 1
    elif status in ("偏快", "偏慢"):
        bucket["eligible"] += 1
        bucket[{"偏快": "fast", "偏慢": "slow"}[status]] += 1
    elif status == "疑似中断":
        bucket["eligible"] += 1
        bucket["interrupted"] += 1
    elif status == "同刻顺序待核实":
        bucket["ambiguous"] += 1
    elif status == "缺少结束依据":
        bucket["missing_end"] += 1
    elif status == "资料不全":
        bucket["incomplete"] += 1
    else:
        bucket["no_standard"] += 1


def _rate(bucket):
    return bucket["normal"] / bucket["eligible"] if bucket["eligible"] else None


def _sku_direction(fast, slow):
    if fast == 0 and slow == 0:
        return "无偏快偏慢"
    if slow == 0 or fast * SKU_DIRECTION_RATIO_DENOMINATOR >= slow * SKU_DIRECTION_RATIO_NUMERATOR:
        return "整体偏快"
    if fast == 0 or slow * SKU_DIRECTION_RATIO_DENOMINATOR >= fast * SKU_DIRECTION_RATIO_NUMERATOR:
        return "整体偏慢"
    return "有快有慢"


def rebuild_day(db, day, *, current_only=True):
    db.execute(delete(DashboardDaily).where(DashboardDaily.day == day))
    rules = RuleBook(db.scalars(select(Rule).order_by(Rule.id)))
    grouped = {}
    for warehouse, fact in db.execute(
        select(Fact.warehouse, Fact.evidence).where(Fact.day == day).order_by(Fact.warehouse, Fact.ordinal)
    ):
        current = rules.both(fact, warehouse)[1]
        key = (warehouse, fact["employee_id"], fact["sku"])
        row = grouped.get(key)
        if row is None:
            row = {
                "employee_name": fact.get("employee_name") or "",
                "sku_name": fact.get("sku_name") or "",
                "season": fact.get("season"),
                "method": fact.get("method"),
                **_bucket(),
            }
            grouped[key] = row
        _add_status(row, current["status"])
    stamp = datetime.now(TZ).replace(tzinfo=None).isoformat(timespec="microseconds")
    for (warehouse, employee_id, sku), row in grouped.items():
        db.add(DashboardDaily(day=day, warehouse=warehouse, employee_id=employee_id, sku=sku,
                              updated_at=stamp, **row))
    _refresh_alerts(db, day, grouped, stamp)


def rebuild_range(db, start, end):
    for day in (start + timedelta(days=i) for i in range((end - start).days + 1)):
        rebuild_day(db, day)


def ensure_history(db):
    days = sorted({day for day, in db.execute(select(Batch.day).where(Batch.revision.is_not(None)))})
    existing = {day for day, in db.execute(select(DashboardDaily.day).distinct())}
    for day in days:
        if day not in existing:
            rebuild_day(db, day)


def _refresh_alerts(db, day, grouped, stamp):
    by_employee = defaultdict(lambda: {"employee_name": "", **_bucket()})
    for (warehouse, employee_id, _), row in grouped.items():
        target = by_employee[warehouse, employee_id]
        target["employee_name"] = row["employee_name"]
        for key in target:
            if key not in ("employee_name",):
                target[key] += row[key]
    for (warehouse, employee_id), counts in by_employee.items():
        rate = _rate(counts)
        alert = db.get(DashboardAlert, (day, warehouse, employee_id))
        anomaly_rate = 1 - rate if rate is not None else 0
        triggered = counts["eligible"] >= ALERT_MIN_ELIGIBLE and Decimal(str(anomaly_rate)) >= ALERT_RATE
        if not triggered and alert is None:
            continue
        if alert is None:
            alert = DashboardAlert(day=day, warehouse=warehouse, employee_id=employee_id,
                                   first_triggered_at=stamp)
            db.add(alert)
        alert.employee_name = counts["employee_name"]
        for key in ("scans", "eligible", "normal", "fast", "slow", "interrupted"):
            setattr(alert, key, counts[key])
        alert.anomaly_rate = f"{anomaly_rate * 100:.2f}"
        alert.last_seen_at = stamp
        if triggered:
            alert.status, alert.recovered_at = "active", None
        elif alert.status == "active":
            alert.status, alert.recovered_at = "recovered", stamp
    # A refreshed same-day snapshot can remove an employee entirely. Treat
    # that as recovered so an earlier active alert cannot remain stale forever.
    active = db.scalars(select(DashboardAlert).where(
        DashboardAlert.day == day, DashboardAlert.status == "active"
    )).all()
    for alert in active:
        if (alert.warehouse, alert.employee_id) not in by_employee:
            alert.status, alert.recovered_at, alert.last_seen_at = "recovered", stamp, stamp
    cutoff = day - timedelta(days=ALERT_RETENTION_DAYS)
    db.execute(delete(DashboardAlert).where(DashboardAlert.day < cutoff))


def _where_daily(query, start, end, warehouses, *, complete_only=False):
    query = query.where(DashboardDaily.day.between(start, end))
    query = query.where(DashboardDaily.warehouse.in_(VISIBLE_WAREHOUSES))
    if warehouses:
        query = query.where(DashboardDaily.warehouse.in_(warehouses))
    if complete_only:
        # Long-term views use published full-day batches. A test or imported
        # historical aggregate without a Batch row remains eligible.
        query = query.outerjoin(
            Batch,
            (Batch.day == DashboardDaily.day) & (Batch.warehouse == DashboardDaily.warehouse),
        ).where(
            Batch.day.is_(None) | _complete_batch_filter()
        )
    return query


def _complete_batch_filter():
    """Return the shared predicate for a published full-day batch.

    A batch can be marked failed after its complete revision was already
    published. In that case the saved facts are still the authoritative
    full-day snapshot, so status alone must not remove the day from a
    long-term dashboard query.
    """
    return Batch.revision.is_not(None) & Batch.published.is_not(None)


def _aggregate(rows):
    result = _bucket()
    for row in rows:
        for key in result:
            result[key] += getattr(row, key)
    return result


def _trend(values):
    points = [(index, value) for index, value in enumerate(values) if value is not None]
    if len(points) < 7:
        return {"direction": "insufficient", "change": None, "slope": None, "points": len(points)}
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    denominator = sum((x - mean_x) ** 2 for x, _ in points)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / denominator if denominator else 0
    change = slope * (len(values) - 1)
    direction = "improving" if change >= 0.05 else "declining" if change <= -0.05 else "stable"
    return {"direction": direction, "change": round(change * 100, 2), "slope": round(slope * 100, 4), "points": len(points)}


def employee_rows(db, start, end, warehouses, name="", page=1, size=20, alert_day=None,
                  sort_by="scans", sort_order="desc"):
    query = _where_daily(select(DashboardDaily), start, end, warehouses, complete_only=True)
    rows = list(db.scalars(query))
    grouped = defaultdict(lambda: {"employee_name": "", "days": defaultdict(_bucket), **_bucket()})
    for row in rows:
        key = row.warehouse, row.employee_id
        item = grouped[key]
        item["employee_name"] = row.employee_name
        day_counts = item["days"][row.day]
        for key_name in _bucket():
            value = getattr(row, key_name)
            day_counts[key_name] += value
            item[key_name] += value
    if name:
        name = name.casefold()
        grouped = {key: value for key, value in grouped.items() if name in value["employee_name"].casefold()}
    items = []
    for (warehouse, employee_id), item in grouped.items():
        rates = [_rate(item["days"][day]) for day in sorted(item["days"])]
        trend = _trend(rates)
        rate = _rate(item)
        item.update(warehouse=warehouse, warehouse_name=WAREHOUSES[warehouse], employee_id=employee_id,
                    normal_rate=round(rate * 100, 2) if rate is not None else None,
                    anomaly_rate=round((1 - rate) * 100, 2) if rate is not None else None,
                    abnormal=item["fast"] + item["slow"] + item["interrupted"],
                    trend=trend, alert=False)
        items.append(item)
    alert_keys = {(row.warehouse, row.employee_id) for row in db.scalars(
        select(DashboardAlert).where(DashboardAlert.day == (alert_day or end), DashboardAlert.status == "active")
    )}
    for item in items:
        item["alert"] = (item["warehouse"], item["employee_id"]) in alert_keys
        item.pop("days", None)
    def sort_value(item):
        value = item.get(sort_by)
        return value if value is not None else -1
    items.sort(key=lambda item: (sort_value(item), item["employee_name"]), reverse=sort_order == "desc")
    total = len(items)
    return {"items": items[(page - 1) * size:page * size], "total": total, "page": page, "size": size}


def employee_detail_rows(db, start, end, warehouse, employee_id, page=1, size=50, include_end=False):
    if warehouse not in VISIBLE_WAREHOUSES:
        return {"items": [], "total": 0, "page": page, "size": size, "start": start, "end": end}
    rules = RuleBook(db.scalars(select(Rule).order_by(Rule.id)))
    complete = _complete_batch_filter()
    query = (select(Fact)
             .join(Batch, (Batch.day == Fact.day) & (Batch.warehouse == Fact.warehouse))
             .where(Fact.day.between(start, end), Fact.warehouse == warehouse,
                     Fact.employee_id == employee_id,
                     or_(complete, Fact.day == end) if include_end else complete)
             .order_by(Fact.day, Fact.ordinal))
    rows = list(db.scalars(query))
    total = len(rows)
    items = []
    for row in rows[(page - 1) * size:page * size]:
        evidence = row.evidence
        current = rules.both(evidence, warehouse)[1]
        interval_us = evidence.get("interval_us")
        items.append({**evidence, "day": row.day, "warehouse": warehouse,
                      "status": current["status"], "reason": current["reason"],
                      "standard_seconds": current["seconds"],
                      "normal_low_seconds": current["low"],
                      "normal_high_seconds": current["high"],
                      "interval": interval_us / 1_000_000 if interval_us is not None else None})
    return {"items": items, "total": total, "page": page, "size": size,
            "start": start, "end": end}


def sku_detail_rows(db, warehouse, sku, page, size, start=None, end=None):
    if warehouse not in VISIBLE_WAREHOUSES:
        return {"items": [], "total": 0, "page": page, "size": size,
                "start": None, "end": None, "warehouse": warehouse, "sku": sku}
    filters = (
        Fact.warehouse.in_(VISIBLE_WAREHOUSES),
        Fact.warehouse == warehouse,
        Fact.sku == sku,
    )
    if start is not None:
        filters += (Fact.day >= start,)
    if end is not None:
        filters += (Fact.day <= end,)
    joined_filters = filters + (_complete_batch_filter(),)
    total, first_day, last_day = db.execute(
        select(func.count(), func.min(Fact.day), func.max(Fact.day))
        .join(Batch, (Batch.day == Fact.day) & (Batch.warehouse == Fact.warehouse))
        .where(*joined_filters)
    ).one()
    query = (
        select(Fact)
        .join(Batch, (Batch.day == Fact.day) & (Batch.warehouse == Fact.warehouse))
        .where(*joined_filters)
        .order_by(Fact.day.desc(), Fact.ordinal.desc())
        .offset((page - 1) * size).limit(size)
    )
    rules = RuleBook(db.scalars(select(Rule).order_by(Rule.id)))
    items = []
    for row in db.scalars(query):
        evidence = row.evidence
        current = rules.both(evidence, warehouse)[1]
        interval_us = evidence.get("interval_us")
        items.append({
            "day": row.day, "ordinal": row.ordinal,
            "scanned_at": evidence["scanned_at"], "sku_name": evidence.get("sku_name"),
            "employee_id": row.employee_id, "employee_name": row.employee_name,
            "status": current["status"], "reason": current["reason"],
            "normal_low_seconds": current["low"], "normal_high_seconds": current["high"],
            "interval": interval_us / 1_000_000 if interval_us is not None else None,
        })
    return {"items": items, "total": total, "page": page, "size": size,
            "start": first_day, "end": last_day, "warehouse": warehouse, "sku": sku}


def employee_trend(db, start, end, warehouse, employee_id):
    if warehouse not in VISIBLE_WAREHOUSES:
        return {"warehouse": warehouse, "warehouse_name": WAREHOUSES.get(warehouse, warehouse),
                "employee_id": employee_id, "employee_name": "", "series": [],
                "trend": _trend([])}
    rows = list(db.scalars(_where_daily(select(DashboardDaily).where(
        DashboardDaily.warehouse == warehouse, DashboardDaily.employee_id == employee_id), start, end, None,
        complete_only=True)
    ))
    by_day = defaultdict(_bucket)
    name = ""
    for row in rows:
        name = row.employee_name
        for key in _bucket():
            by_day[row.day][key] += getattr(row, key)
    days = sorted({row.day for row in rows})
    series = []
    for day in days:
        counts = by_day.get(day, _bucket())
        series.append({"day": day, **counts, "normal_rate": round((_rate(counts) or 0) * 100, 2) if counts["eligible"] else None})
    return {"warehouse": warehouse, "warehouse_name": WAREHOUSES[warehouse], "employee_id": employee_id,
            "employee_name": name, "series": series, "trend": _trend([row["normal_rate"] / 100 if row["normal_rate"] is not None else None for row in series])}


def warehouse_trend(db, start, end, warehouses):
    rows = list(db.scalars(_where_daily(select(DashboardDaily), start, end, warehouses, complete_only=True)))
    days = sorted({row.day for row in rows})
    grouped = defaultdict(_bucket)
    for row in rows:
        target = grouped[row.day, row.warehouse]
        for key in _bucket():
            target[key] += getattr(row, key)
    items = []
    for warehouse in warehouses:
        for day in days:
            counts = grouped.get((day, warehouse), _bucket())
            items.append({"day": day, "warehouse": warehouse, "warehouse_name": WAREHOUSES[warehouse],
                          **counts, "normal_rate": round((_rate(counts) or 0) * 100, 2) if counts["eligible"] else None})
    return items


def sku_rows(db, start, end, warehouses, search="", page=1, size=20,
             sort_by="anomaly_rate", sort_order="desc"):
    rows = list(db.scalars(_where_daily(select(DashboardDaily), start, end, warehouses, complete_only=True)))
    grouped = defaultdict(lambda: {"employee_ids": set(), **_bucket()})
    for row in rows:
        key = row.warehouse, row.sku
        item = grouped[key]
        item.update(sku_name=row.sku_name, season=row.season, method=row.method)
        item["employee_ids"].add(row.employee_id)
        for key_name in _bucket():
            item[key_name] += getattr(row, key_name)
    items = []
    for (warehouse, sku), item in grouped.items():
        if item["eligible"] < ALERT_MIN_ELIGIBLE:
            continue
        if search and search.casefold() not in (sku + item.get("sku_name", "")).casefold():
            continue
        rate = _rate(item) or 0
        item.update(sku=sku, warehouse=warehouse, warehouse_name=WAREHOUSES[warehouse],
                   employee_count=len(item["employee_ids"]), normal_rate=round(rate * 100, 2),
                   anomaly_rate=round((1 - rate) * 100, 2), abnormal=item["fast"] + item["slow"] + item["interrupted"],
                   overall_direction=_sku_direction(item["fast"], item["slow"]))
        item.pop("employee_ids", None)
        items.append(item)
    def sort_value(item):
        value = item.get(sort_by)
        return value if value is not None else -1
    items.sort(key=lambda item: (sort_value(item), item["sku"]), reverse=sort_order == "desc")
    return {"items": items[(page - 1) * size:page * size], "total": len(items), "page": page, "size": size}


def summary(db, day, warehouses, start=None, end=None):
    warehouses = tuple(warehouses or SYNC_WAREHOUSES)
    metric_start = start if start is not None else day
    metric_end = end if end is not None else day
    alert_day = start if start is not None else day
    trend_start = start if start is not None else day - timedelta(days=TREND_DAYS - 1)
    trend_end = end if end is not None else day
    current_rows = list(db.scalars(_where_daily(select(DashboardDaily), metric_start, metric_end, warehouses)))
    counts = _aggregate(current_rows)
    alerts = [row for row in db.scalars(select(DashboardAlert).where(
        DashboardAlert.day == alert_day, DashboardAlert.warehouse.in_(warehouses)
    ).order_by(DashboardAlert.status, DashboardAlert.anomaly_rate.desc()))
              if not is_excluded_employee(row.employee_name)]
    coverage = []
    parts = {part.warehouse: part for part in db.scalars(select(Batch).where(Batch.day == day))}
    for warehouse in warehouses:
        part = parts.get(warehouse)
        coverage.append({"warehouse": warehouse, "name": WAREHOUSES[warehouse],
                         "status": part.status if part else "pending", "complete": bool(part and part.revision),
                         "total": part.total if part else 0, "checked": part.checked if part else None,
                         "published": part.published if part else None})
    rate = _rate(counts)
    warehouse_metrics = {}
    for warehouse in warehouses:
        warehouse_counts = _aggregate(row for row in current_rows if row.warehouse == warehouse)
        warehouse_rate = _rate(warehouse_counts)
        warehouse_counts["normal_rate"] = round(warehouse_rate * 100, 2) if warehouse_rate is not None else None
        warehouse_counts["anomaly_rate"] = round((1 - warehouse_rate) * 100, 2) if warehouse_rate is not None else None
        warehouse_metrics[warehouse] = warehouse_counts
    return {"day": day, "start": start, "metric": {**counts,
            "normal_rate": round(rate * 100, 2) if rate is not None else None,
            "anomaly_rate": round((1 - rate) * 100, 2) if rate is not None else None},
            "alerts": [alert_dict(row) for row in alerts], "coverage": coverage,
            "warehouse_metrics": warehouse_metrics,
            "warehouse_trend": warehouse_trend(db, trend_start, trend_end, warehouses),
            "start": metric_start, "end": metric_end, "alert_day": alert_day}


def alert_dict(row):
    return {key: getattr(row, key) for key in ("day", "warehouse", "employee_id", "employee_name", "scans",
            "eligible", "normal", "fast", "slow", "interrupted", "anomaly_rate", "status",
            "first_triggered_at", "last_seen_at", "recovered_at")}
