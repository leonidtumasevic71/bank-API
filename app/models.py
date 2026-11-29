"""PostgreSQL storage; money is never represented as floating point."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def uid():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("currency IN ('RUB','BYN','USD','EUR')"),
        CheckConstraint("status IN ('open','closed')"),
        CheckConstraint("client_id IS NULL OR balance >= 0"),
        CheckConstraint("status != 'closed' OR balance = 0"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    client_id: Mapped[str | None] = mapped_column(ForeignKey("clients.id"), index=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(10), default="open")
    balance: Mapped[Decimal] = mapped_column(Numeric(24, 2), default=Decimal("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Rate(Base):
    __tablename__ = "rates"
    __table_args__ = (
        CheckConstraint("byn_per_unit IS NULL OR byn_per_unit > 0"),
        CheckConstraint("currency IN ('RUB','BYN','USD','EUR')"),
        CheckConstraint("cashless_buy_spread_bps BETWEEN 0 AND 5000"),
        CheckConstraint("cashless_sell_spread_bps BETWEEN 0 AND 5000"),
        CheckConstraint("cash_buy_spread_bps BETWEEN 0 AND 5000"),
        CheckConstraint("cash_sell_spread_bps BETWEEN 0 AND 5000"),
    )
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    byn_per_unit: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="uninitialized")
    rate_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cashless_buy_spread_bps: Mapped[int] = mapped_column(Integer, default=50)
    cashless_sell_spread_bps: Mapped[int] = mapped_column(Integer, default=50)
    cash_buy_spread_bps: Mapped[int] = mapped_column(Integer, default=100)
    cash_sell_spread_bps: Mapped[int] = mapped_column(Integer, default=100)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Quote(Base):
    __tablename__ = "quotes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"))
    source_account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    destination_account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source_amount: Mapped[Decimal] = mapped_column(Numeric(24, 2))
    destination_amount: Mapped[Decimal] = mapped_column(Numeric(24, 2))
    exchange_rate: Mapped[Decimal] = mapped_column(Numeric(30, 16))
    rate_source: Mapped[str | None] = mapped_column(String(20))
    rate_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_buy_spread_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    destination_sell_spread_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Operation(Base):
    __tablename__ = "operations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(20))
    source_account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id"))
    destination_account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source_amount: Mapped[Decimal] = mapped_column(Numeric(24, 2))
    destination_amount: Mapped[Decimal] = mapped_column(Numeric(24, 2))
    source_currency: Mapped[str] = mapped_column(String(3))
    destination_currency: Mapped[str] = mapped_column(String(3))
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(30, 16))
    quote_id: Mapped[str | None] = mapped_column(ForeignKey("quotes.id"), unique=True)
    description: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Entry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (CheckConstraint("amount != 0"), Index("ix_entries_account_time", "account_id", "created_at", "id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    operation_id: Mapped[str] = mapped_column(ForeignKey("operations.id"), index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Idempotency(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("principal", "key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    principal: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)


class Scenario(Base):
    __tablename__ = "test_scenarios"
    __table_args__ = (UniqueConstraint("client_id", "idempotency_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    mode: Mapped[str] = mapped_column(String(20))
    delay_seconds: Mapped[int] = mapped_column(Integer, default=0)
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)
