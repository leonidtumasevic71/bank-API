import hashlib
import json
import secrets
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext

from sqlalchemy import select, text

from app.models import Account, ApiKey, Entry, Idempotency, Operation, Rate, now, uid

CURRENCIES = ("RUB", "BYN", "USD", "EUR")
CENT = Decimal("0.01")
MAX_BALANCE = Decimal("999999999999999999.99")


class BankError(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status


def money(value):
    return format(value, ".2f")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def issue_key(session, client_id):
    raw = "bk_" + secrets.token_urlsafe(32)
    key = ApiKey(client_id=client_id, key_hash=digest(raw))
    session.add(key)
    session.flush()
    return key, raw


def account_out(a):
    return dict(id=a.id, number=a.number, name=a.name, currency=a.currency, status=a.status,
                balance=money(a.balance), created_at=a.created_at, closed_at=a.closed_at)


def operation_out(op):
    return dict(id=op.id, kind=op.kind, status="completed", source_account_id=op.source_account_id,
                destination_account_id=op.destination_account_id, source_amount=money(op.source_amount),
                destination_amount=money(op.destination_amount), source_currency=op.source_currency,
                destination_currency=op.destination_currency,
                exchange_rate=str(op.exchange_rate) if op.exchange_rate is not None else None,
                quote_id=op.quote_id, description=op.description, created_at=op.created_at.isoformat())


def own_account(session, account_id, client_id, lock=False):
    query = select(Account).where(Account.id == account_id, Account.client_id == client_id)
    if lock:
        query = query.with_for_update()
    account = session.scalar(query)
    if not account:
        raise BankError("account_not_found", "Account not found", 404)
    return account


def require_open(account):
    if account.status != "open":
        raise BankError("account_closed", "Account is closed", 409)


def destination(session, number):
    account = session.scalar(select(Account).where(Account.number == number, Account.client_id.is_not(None)))
    if not account:
        raise BankError("recipient_not_found", "Recipient account not found", 404)
    return account


def lock_accounts(session, ids):
    # Every mutation uses the same order, including bank FX/funding accounts.
    return {a.id: a for a in session.scalars(select(Account).where(Account.id.in_(ids))
            .order_by(Account.id).with_for_update().execution_options(populate_existing=True))}


def idempotent(session, principal, key, payload, perform):
    if not key or not key.strip() or len(key) > 128:
        raise BankError("idempotency_key_required", "Idempotency-Key must contain 1..128 characters", 422)
    lock = int.from_bytes(hashlib.sha256(f"{principal}:{key}".encode()).digest()[:8], "big", signed=True)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    request_hash = digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    record = session.scalar(select(Idempotency).where(Idempotency.principal == principal, Idempotency.key == key))
    if record:
        if record.request_hash != request_hash:
            raise BankError("idempotency_conflict", "This key was used with a different request", 409)
        result = record.response
        session.commit()
        return result, True
    result = perform()
    session.add(Idempotency(principal=principal, key=key, request_hash=request_hash, response=result))
    session.commit()
    return result, False


def post(session, operation, movements):
    timestamp = now()
    operation.created_at = timestamp
    session.add(operation)
    session.flush()
    for account, delta in movements:
        if abs(account.balance + delta) > MAX_BALANCE:
            raise BankError("balance_capacity_exceeded", "Resulting balance exceeds simulator capacity", 422)
        account.balance += delta
        session.add(Entry(operation_id=operation.id, account_id=account.id, currency=account.currency,
                          amount=delta, created_at=timestamp))
    session.flush()
    return operation_out(operation)


def initialize(session):
    """Idempotent bootstrap; FX rates are fetched from NBRB on demand."""
    session.execute(text("SELECT pg_advisory_xact_lock(198254036)"))
    for currency in CURRENCIES:
        if not session.get(Account, "system-" + currency):
            session.add(Account(id="system-" + currency, client_id=None, number="SYSTEM-" + currency,
                                name="Bank settlement " + currency, currency=currency, balance=Decimal("0")))
        if not session.get(Rate, currency):
            session.add(Rate(currency=currency, byn_per_unit=None, source="uninitialized"))
    session.commit()


def calculate(session, source, target, amount):
    """Calculate client FX using official BYN rates and bank cashless spreads.

    The bank buys the source currency from the customer (buy spread) and sells
    the destination currency to the customer (sell spread). Same-currency
    transfers remain 1:1 and do not incur FX spreads.
    """
    if source.currency == target.currency:
        return Decimal("1").quantize(Decimal("0.0000000000000001")), amount

    rates = {r.currency: r for r in session.scalars(select(Rate))}
    source_rate = rates.get(source.currency)
    target_rate = rates.get(target.currency)
    if (
        source_rate is None or target_rate is None
        or source_rate.byn_per_unit is None or target_rate.byn_per_unit is None
        or source_rate.source != "nbrb" or target_rate.source != "nbrb"
        or source_rate.fetched_at is None or target_rate.fetched_at is None
    ):
        raise BankError(
            "fx_rate_unavailable",
            "Актуальные курсы НБРБ не загружены. Обмен заблокирован.",
            503,
        )

    with localcontext() as ctx:
        ctx.prec = 60
        ten_thousand = Decimal("10000")
        source_buy_factor = (
            ten_thousand - Decimal(source_rate.cashless_buy_spread_bps)
        ) / ten_thousand
        target_sell_factor = (
            ten_thousand + Decimal(target_rate.cashless_sell_spread_bps)
        ) / ten_thousand
        if source_buy_factor <= 0:
            raise BankError("fx_policy_invalid", "Invalid source currency buy spread", 503)
        # BYN value received for one source unit, divided by BYN cost of one
        # destination unit. All rates are normalized to one currency unit.
        rate = (
            source_rate.byn_per_unit * source_buy_factor
            / (target_rate.byn_per_unit * target_sell_factor)
        ).quantize(Decimal("0.0000000000000001"), rounding=ROUND_HALF_UP)
        converted = (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP)

    if converted <= 0:
        raise BankError("amount_too_small", "Converted amount rounds to zero", 422)
    if converted > Decimal("1000000000000"):
        raise BankError("amount_too_large", "Converted amount exceeds transaction capacity", 422)
    return rate, converted

