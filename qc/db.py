from datetime import date

from sqlalchemy import Date, Index, Integer, JSON, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


IDENTIFIER = String(160).with_variant(String(160, collation="utf8mb4_bin"), "mysql")


class Base(DeclarativeBase):
    pass


class Rule(Base):
    __tablename__ = "qc_rule_version"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    effective_at: Mapped[str] = mapped_column(String(32), unique=True)
    break_minutes: Mapped[str] = mapped_column(String(32))
    entries: Mapped[list] = mapped_column(JSON)


class Batch(Base):
    __tablename__ = "qc_batch"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(12), primary_key=True)
    revision: Mapped[str | None] = mapped_column(String(64))
    total: Mapped[int] = mapped_column(Integer, default=0)
    published: Mapped[str | None] = mapped_column(String(40))
    checked: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(String(240), default="")


class Fact(Base):
    __tablename__ = "qc_interval"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(12), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[str] = mapped_column(IDENTIFIER)
    employee_name: Mapped[str] = mapped_column(String(160))
    sku: Mapped[str] = mapped_column(IDENTIFIER)
    evidence: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        Index("ix_qc_person_day", "day", "warehouse", "employee_id"),
        Index("ix_qc_sku_day", "day", "sku"),
        Index("ix_qc_warehouse_sku_day", "warehouse", "sku", "day", "ordinal"),
    )


class SkuCatalog(Base):
    __tablename__ = "qc_sku_catalog"
    sku_code: Mapped[str] = mapped_column(IDENTIFIER, primary_key=True)
    sku_name: Mapped[str | None] = mapped_column(String(240))
    season: Mapped[str | None] = mapped_column(String(20))
    method: Mapped[str | None] = mapped_column(String(12))
    collected_at: Mapped[str] = mapped_column(String(40))


class SkuSyncState(Base):
    __tablename__ = "qc_sku_sync_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(16), default="never")
    message: Mapped[str] = mapped_column(String(240), default="")
    checked: Mapped[str | None] = mapped_column(String(40))
    collected_at: Mapped[str | None] = mapped_column(String(40))
    total: Mapped[int] = mapped_column(Integer, default=0)


class DashboardDaily(Base):
    __tablename__ = "qc_dashboard_daily"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(12), primary_key=True)
    employee_id: Mapped[str] = mapped_column(IDENTIFIER, primary_key=True)
    sku: Mapped[str] = mapped_column(IDENTIFIER, primary_key=True)
    employee_name: Mapped[str] = mapped_column(String(160), default="")
    sku_name: Mapped[str] = mapped_column(String(240), default="")
    season: Mapped[str | None] = mapped_column(String(20))
    method: Mapped[str | None] = mapped_column(String(12))
    scans: Mapped[int] = mapped_column(Integer, default=0)
    eligible: Mapped[int] = mapped_column(Integer, default=0)
    normal: Mapped[int] = mapped_column(Integer, default=0)
    fast: Mapped[int] = mapped_column(Integer, default=0)
    slow: Mapped[int] = mapped_column(Integer, default=0)
    interrupted: Mapped[int] = mapped_column(Integer, default=0)
    ambiguous: Mapped[int] = mapped_column(Integer, default=0)
    missing_end: Mapped[int] = mapped_column(Integer, default=0)
    incomplete: Mapped[int] = mapped_column(Integer, default=0)
    no_standard: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[str] = mapped_column(String(40), default="")
    __table_args__ = (
        Index("ix_qc_dashboard_employee_day", "day", "warehouse", "employee_id"),
        Index("ix_qc_dashboard_sku_day", "day", "warehouse", "sku"),
    )


class DashboardAlert(Base):
    __tablename__ = "qc_dashboard_alert"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(12), primary_key=True)
    employee_id: Mapped[str] = mapped_column(IDENTIFIER, primary_key=True)
    employee_name: Mapped[str] = mapped_column(String(160), default="")
    scans: Mapped[int] = mapped_column(Integer, default=0)
    eligible: Mapped[int] = mapped_column(Integer, default=0)
    normal: Mapped[int] = mapped_column(Integer, default=0)
    fast: Mapped[int] = mapped_column(Integer, default=0)
    slow: Mapped[int] = mapped_column(Integer, default=0)
    interrupted: Mapped[int] = mapped_column(Integer, default=0)
    anomaly_rate: Mapped[str] = mapped_column(String(24), default="0")
    status: Mapped[str] = mapped_column(String(16), default="active")
    first_triggered_at: Mapped[str] = mapped_column(String(40), default="")
    last_seen_at: Mapped[str] = mapped_column(String(40), default="")
    recovered_at: Mapped[str | None] = mapped_column(String(40))
    __table_args__ = (Index("ix_qc_dashboard_alert_status", "day", "warehouse", "status"),)


def database(url):
    engine = create_engine(url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
