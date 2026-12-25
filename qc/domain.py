from bisect import bisect_right
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import groupby
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

TZ = ZoneInfo("Asia/Shanghai")
Warehouse = Literal["puda", "haochun", "yayi"]
Season = Literal["四季款", "冬季款", "夏季款"]
Method = Literal["全检", "半检"]
WAREHOUSES = {"puda": "普达仓", "haochun": "好春仓", "yayi": "雅艺仓"}
VISIBLE_WAREHOUSES = ("haochun",)
SYNC_WAREHOUSES = VISIBLE_WAREHOUSES
EMPLOYEE_NAME_MARKER = "佰新"
STATUSES = ("正常", "偏快", "偏慢", "疑似中断", "缺少结束依据", "资料不全", "同刻顺序待核实", "当时无标准", "尚无标准")
Positive = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=4)]
Percent = Annotated[Decimal, Field(ge=0, max_digits=9, decimal_places=4)]


def local_now():
    return datetime.now(TZ).replace(tzinfo=None).isoformat(timespec="microseconds")


def is_excluded_employee(name):
    return isinstance(name, str) and EMPLOYEE_NAME_MARKER in name


class Standard(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse: Warehouse
    season: Season
    method: Method
    seconds: Positive
    fast: Annotated[Percent, Field(le=100)]
    slow: Percent


class RuleEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0)
    break_minutes: Positive
    entries: list[Standard] = Field(max_length=18)

    @model_validator(mode="after")
    def unique(self):
        if len({(e.warehouse, e.season, e.method) for e in self.entries}) != len(self.entries):
            raise ValueError("同一仓库、款型、检验方式只能保存一次")
        return self


def make_intervals(rows):
    """Sequence is evidence only when every scan in a tied group has a distinct sequence."""
    rows.sort(key=lambda r: (r["employee_id"], r["scanned_at"], r["event_id"]))
    for _, employee_group in groupby(rows, key=lambda r: r["employee_id"]):
        ordered = []
        for _, tied_group in groupby(employee_group, key=lambda r: r["scanned_at"]):
            tied = list(tied_group)
            sequences = {r.get("sequence") for r in tied}
            ambiguous = len(tied) > 1 and (None in sequences or len(sequences) != len(tied))
            if len(tied) > 1 and not ambiguous:
                tied.sort(key=lambda r: r["sequence"])
            ordered.extend((row, ambiguous) for row in tied)
        for index, (row, ambiguous) in enumerate(ordered):
            following, next_ambiguous = ordered[index + 1] if index + 1 < len(ordered) else (None, False)
            end = following["scanned_at"] if following and not ambiguous else None
            delta = datetime.fromisoformat(end) - datetime.fromisoformat(row["scanned_at"]) if end else None
            yield {**row, "ambiguous": ambiguous, "next_at": end,
                   "next_event_id": following["event_id"] if end and not next_ambiguous else None,
                   "next_sku": following["sku"] if end and not next_ambiguous else None,
                   "interval_us": delta // _MICROSECOND if delta is not None else None}


_MICROSECOND = timedelta(microseconds=1)


class RuleBook:
    def __init__(self, versions):
        self.times = []
        self.rules = []
        for version in versions:
            self.times.append(version.effective_at)
            matrix = {}
            for entry in version.entries:
                secs, fast, slow = (Decimal(entry[k]) for k in ("seconds", "fast", "slow"))
                matrix[entry["warehouse"], entry["season"], entry["method"]] = (
                    secs, secs * (1 - fast / 100), secs * (1 + slow / 100))
            self.rules.append((version.id, Decimal(version.break_minutes), matrix))

    def both(self, fact, warehouse):
        pos = bisect_right(self.times, fact["scanned_at"])
        past = self.rules[pos - 1] if pos else None
        current = self.rules[-1] if self.rules else None
        old = self.judge(fact, warehouse, past, "当时无标准")
        new = self.judge(fact, warehouse, current, "尚无标准") if past is not current or current is None else old
        return old, new

    @staticmethod
    def judge(fact, warehouse, rule, unavailable):
        std = rule[2].get((warehouse, fact["season"], fact["method"])) if rule else None
        result = {"version": rule[0] if rule else None, "seconds": std[0] if std else None,
                  "low": std[1] if std else None, "high": std[2] if std else None,
                  "break_minutes": rule[1] if rule else None, "reason": ""}
        duration = Decimal(fact["interval_us"]) / 1000000 if fact["interval_us"] is not None else None
        if fact["ambiguous"]:
            state = "同刻顺序待核实"
        elif duration is None:
            state = "缺少结束依据"
        elif not rule:
            state = unavailable
        elif duration >= rule[1] * 60:
            state = "疑似中断"
        elif not std:
            state = "资料不全"
            missing = [label for key, label in (("season", "款型"), ("method", "检验方式")) if not fact[key]]
            result["reason"] = "缺少" + "、".join(missing or ["该项标准"])
        elif duration < std[1]:
            state = "偏快"
        elif duration > std[2]:
            state = "偏慢"
        else:
            state = "正常"
        return {**result, "status": state}
