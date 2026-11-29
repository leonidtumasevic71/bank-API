import hmac
import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Query, Request, Response, Security
from fastapi.security import APIKeyHeader
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import make_database
from app.models import Account, ApiKey, Base, Client, Entry, Operation, Quote, Rate, Scenario, now, uid
from app.fx_rates import refresh_nbrb_rates
from app.schemas import (AccountIn, AccountOut, ClientIn, FundingIn, OperationOut, QuoteIn, QuoteOut,
                         RatesIn, FxPoliciesIn, FxPoliciesOut, ResetIn, ScenarioIn, TransferIn, AccountPage, ClientOut, ClientCreated,
                         ClientPage, KeyCreated, OperationPage, RatesOut, RatesUpdated, StatementOut, ScenarioOut, HealthOut, ErrorOut,
                         RecipientPage)
from app.service import (BankError, account_out, calculate, destination, digest, idempotent,
                         initialize, issue_key, lock_accounts, money, operation_out, own_account, post, require_open)


def get_session(request: Request):
    with request.app.state.session_factory() as session:
        yield session


Db = Annotated[Session, Depends(get_session)]


client_key_scheme = APIKeyHeader(name="X-API-Key", scheme_name="ClientKey", auto_error=False)
admin_key_scheme = APIKeyHeader(name="X-Admin-Key", scheme_name="AdminKey", auto_error=False)


def client_auth(session: Db, x_api_key: Annotated[str | None, Security(client_key_scheme)] = None):
    key = session.scalar(select(ApiKey).where(ApiKey.key_hash == digest(x_api_key or ""), ApiKey.revoked.is_(False)))
    if not key:
        raise BankError("invalid_api_key", "Invalid or revoked client API key", 401)
    return key.client_id


def admin_auth(request: Request, x_admin_key: Annotated[str | None, Security(admin_key_scheme)] = None):
    expected = request.app.state.admin_key
    if not expected or not hmac.compare_digest(x_admin_key or "", expected):
        raise BankError("invalid_admin_key", "Invalid admin key", 401)


ClientId = Annotated[str, Depends(client_auth)]
Admin = Depends(admin_auth)
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]


def create_app(database_url=None, admin_key=None, test_mode=None):
    app = FastAPI(title="FinControl Bank Simulator", version="1.0.0",
                  responses={code: {"model": ErrorOut} for code in (400, 401, 403, 404, 409, 422, 503)},
                  description="Independent simulated bank. Client: X-API-Key; administration: X-Admin-Key. Money is decimal strings.")
    engine, factory = make_database(database_url)
    app.state.engine, app.state.session_factory = engine, factory
    app.state.admin_key = admin_key if admin_key is not None else os.getenv("BANK_ADMIN_KEY", "")
    app.state.test_mode = test_mode if test_mode is not None else os.getenv("BANK_TEST_MODE", "false").lower() == "true"

    @app.exception_handler(BankError)
    async def bank_error(request, exc):
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Do not reflect raw request values (they can contain credentials).
        return JSONResponse(status_code=422, content={"error": {"code": "validation_error", "message": "Request validation failed",
                            "fields": [{"location": list(e["loc"]), "type": e["type"]} for e in exc.errors()]}})

    @app.exception_handler(IntegrityError)
    async def constraint_error(request, exc):
        return JSONResponse(status_code=409, content={"error": {"code": "constraint_conflict", "message": "Operation conflicts with bank constraints"}})

    @app.get("/health/live", response_model=HealthOut, tags=["health"])
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", response_model=HealthOut, tags=["health"])
    def ready(session: Db):
        try:
            session.execute(text("SELECT 1 FROM alembic_version"))
            count = session.scalar(select(func.count()).select_from(Rate))
            if count != 4:
                raise RuntimeError("Bank not initialized")
        except Exception:
            raise BankError("not_ready", "Database is not initialized or unavailable", 503)
        return {"status": "ready"}

    @app.post("/admin/v1/clients", response_model=ClientCreated, dependencies=[Admin], tags=["admin"], status_code=201)
    def create_client(body: ClientIn, session: Db):
        client = Client(name=body.name)
        session.add(client)
        session.flush()
        key, raw = issue_key(session, client.id)
        session.commit()
        return {"id": client.id, "name": client.name, "api_key": raw, "key_id": key.id}

    @app.get("/admin/v1/clients", response_model=ClientPage, dependencies=[Admin], tags=["admin"])
    def clients(session: Db, limit: Limit = 50, offset: Offset = 0):
        rows = session.scalars(select(Client).order_by(Client.created_at, Client.id).limit(limit).offset(offset)).all()
        return {"items": [{"id": c.id, "name": c.name, "created_at": c.created_at} for c in rows],
                "total": session.scalar(select(func.count()).select_from(Client)), "limit": limit, "offset": offset}

    @app.post("/admin/v1/clients/{client_id}/keys", response_model=KeyCreated, dependencies=[Admin], tags=["admin"], status_code=201)
    def create_key(client_id: str, session: Db):
        if not session.get(Client, client_id):
            raise BankError("client_not_found", "Client not found", 404)
        key, raw = issue_key(session, client_id)
        session.commit()
        return {"id": key.id, "api_key": raw}

    @app.delete("/admin/v1/keys/{key_id}", dependencies=[Admin], tags=["admin"], status_code=204)
    def revoke_key(key_id: str, session: Db):
        key = session.get(ApiKey, key_id)
        if not key:
            raise BankError("key_not_found", "Key not found", 404)
        key.revoked = True
        session.commit()
        return Response(status_code=204)

    @app.put("/admin/v1/rates", response_model=RatesUpdated, dependencies=[Admin], tags=["admin"])
    def set_rates(body: RatesIn, session: Db):
        """Manual BYN-per-unit override. NBRB refresh remains the normal source."""
        for currency in sorted(body.rates):
            rate = session.get(Rate, currency, with_for_update=True)
            if rate:
                rate.byn_per_unit = body.rates[currency]
                rate.source = "manual"
                rate.rate_date = None
                rate.fetched_at = now()
                rate.updated_at = now()
            else:
                session.add(Rate(currency=currency, byn_per_unit=body.rates[currency],
                                 source="manual", fetched_at=now()))
        session.commit()
        return {"updated": sorted(body.rates)}

    @app.put("/admin/v1/fx-policies", response_model=FxPoliciesOut,
             dependencies=[Admin], tags=["admin"])
    def set_fx_policies(body: FxPoliciesIn, session: Db):
        updated = set()
        fields = (
            "cashless_buy_spread_bps", "cashless_sell_spread_bps",
            "cash_buy_spread_bps", "cash_sell_spread_bps",
        )
        for field in fields:
            values = getattr(body, field)
            for currency, spread in values.items():
                if currency == "BYN" and spread != 0:
                    raise BankError("invalid_fx_policy", "BYN spread must remain zero", 422)
                row = session.get(Rate, currency, with_for_update=True)
                if row is None:
                    row = Rate(currency=currency, byn_per_unit=None, source="uninitialized")
                    session.add(row)
                setattr(row, field, spread)
                row.updated_at = now()
                updated.add(currency)
        session.commit()
        return {"updated": sorted(updated)}

    @app.get("/api/v1/me", response_model=ClientOut, tags=["client"])
    def me(client_id: ClientId, session: Db):
        client = session.get(Client, client_id)
        return {"id": client.id, "name": client.name, "created_at": client.created_at}

    @app.get("/api/v1/rates", response_model=RatesOut, tags=["bank"])
    def rates(client_id: ClientId, session: Db):
        rows = refresh_nbrb_rates(session)
        session.commit()
        items = []
        for row in rows:
            official = row.byn_per_unit
            buy = sell = None
            if official is not None:
                buy = official * (Decimal("1") - Decimal(row.cashless_buy_spread_bps) / Decimal("10000"))
                sell = official * (Decimal("1") + Decimal(row.cashless_sell_spread_bps) / Decimal("10000"))
            items.append({
                "currency": row.currency,
                "byn_per_unit": str(official) if official is not None else None,
                "bank_buy_byn_per_unit": str(buy) if buy is not None else None,
                "bank_sell_byn_per_unit": str(sell) if sell is not None else None,
                "cashless_buy_spread_bps": row.cashless_buy_spread_bps,
                "cashless_sell_spread_bps": row.cashless_sell_spread_bps,
                "cash_buy_spread_bps": row.cash_buy_spread_bps,
                "cash_sell_spread_bps": row.cash_sell_spread_bps,
                "source": row.source,
                "rate_date": row.rate_date,
                "fetched_at": row.fetched_at,
                "updated_at": row.updated_at,
            })
        return {"base_currency": "BYN", "source": "nbrb", "items": items}

    @app.post("/api/v1/accounts", response_model=AccountOut, tags=["accounts"], status_code=201)
    def open_account(body: AccountIn, client_id: ClientId, session: Db):
        account = Account(client_id=client_id, number="SIM" + uid().replace("-", ""),
                          name=body.name, currency=body.currency, balance=Decimal("0.00"))
        session.add(account)
        session.commit()
        return account_out(account)

    @app.get("/api/v1/accounts", response_model=AccountPage, tags=["accounts"])
    def accounts(client_id: ClientId, session: Db, limit: Limit = 50, offset: Offset = 0):
        query = select(Account).where(Account.client_id == client_id)
        rows = session.scalars(query.order_by(Account.created_at, Account.id).limit(limit).offset(offset))
        return {"items": [account_out(a) for a in rows], "limit": limit, "offset": offset,
                "total": session.scalar(select(func.count()).select_from(Account).where(Account.client_id == client_id))}

    @app.get("/api/v1/recipients", response_model=RecipientPage, tags=["recipients"])
    def search_recipients(
        client_id: ClientId,
        session: Db,
        query: Annotated[str, Query(min_length=2, max_length=100)],
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        offset: Offset = 0,
    ):
        """Find other clients by name and return only their open-account details.

        This simulator endpoint is intentionally client-authenticated. It does not
        expose recipient balances, internal account IDs, client IDs or API keys.
        """
        from sqlalchemy import distinct

        search = query.strip()
        if len(search) < 2:
            raise BankError("recipient_query_too_short", "Recipient search must contain at least 2 characters", 422)

        # Escape SQL LIKE metacharacters so user input is treated as literal text.
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        match_filter = Client.name.ilike(pattern, escape="\\")
        client_query = (
            select(Client)
            .join(Account, Account.client_id == Client.id)
            .where(
                Client.id != client_id,
                Account.status == "open",
                match_filter,
            )
            .distinct()
            .order_by(Client.name, Client.id)
        )
        total = session.scalar(
            select(func.count(distinct(Client.id)))
            .select_from(Client)
            .join(Account, Account.client_id == Client.id)
            .where(
                Client.id != client_id,
                Account.status == "open",
                match_filter,
            )
        ) or 0
        clients = session.scalars(client_query.limit(limit).offset(offset)).all()
        if not clients:
            return {"items": [], "total": total, "limit": limit, "offset": offset}

        client_ids = [item.id for item in clients]
        account_rows = session.scalars(
            select(Account)
            .where(Account.client_id.in_(client_ids), Account.status == "open")
            .order_by(Account.client_id, Account.currency, Account.number)
        ).all()
        accounts_by_client: dict[str, list[dict]] = {item.id: [] for item in clients}
        for item in account_rows:
            accounts_by_client[item.client_id].append({
                "number": item.number,
                "name": item.name,
                "currency": item.currency,
            })
        return {
            "items": [
                {"name": item.name, "accounts": accounts_by_client[item.id]}
                for item in clients
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @app.get("/api/v1/accounts/{account_id}", response_model=AccountOut, tags=["accounts"])
    def account(account_id: str, client_id: ClientId, session: Db):
        return account_out(own_account(session, account_id, client_id))

    @app.post("/api/v1/accounts/{account_id}/close", response_model=AccountOut, tags=["accounts"])
    def close(account_id: str, client_id: ClientId, session: Db):
        account = own_account(session, account_id, client_id, lock=True)
        if account.balance != 0:
            raise BankError("account_not_empty", "Account balance must be zero before closing", 409)
        if account.status != "closed":
            account.status, account.closed_at = "closed", now()
        session.commit()
        return account_out(account)

    @app.post("/api/v1/quotes", response_model=QuoteOut, tags=["transfers"], status_code=201)
    def quote(body: QuoteIn, client_id: ClientId, session: Db):
        source = own_account(session, body.source_account_id, client_id)
        target = destination(session, body.destination_account_number)
        require_open(source)
        require_open(target)
        if source.id == target.id:
            raise BankError("same_account", "Source and destination must differ")
        if source.currency != target.currency:
            rate_rows = {row.currency: row for row in refresh_nbrb_rates(session)}
            source_rate = rate_rows[source.currency]
            target_rate = rate_rows[target.currency]
        else:
            source_rate = target_rate = None
        rate, amount = calculate(session, source, target, body.amount)
        q = Quote(
            client_id=client_id, source_account_id=source.id, destination_account_id=target.id,
            source_amount=body.amount, destination_amount=amount, exchange_rate=rate,
            rate_source="nbrb" if source_rate is not None else None,
            rate_date=min(source_rate.rate_date, target_rate.rate_date) if source_rate is not None else None,
            source_buy_spread_bps=source_rate.cashless_buy_spread_bps if source_rate is not None else None,
            destination_sell_spread_bps=target_rate.cashless_sell_spread_bps if target_rate is not None else None,
            expires_at=now() + timedelta(seconds=60),
        )
        session.add(q)
        session.commit()
        return {"id": q.id, "source_account_id": source.id, "destination_account_number": target.number,
                "source_currency": source.currency, "destination_currency": target.currency,
                "source_amount": money(q.source_amount), "destination_amount": money(q.destination_amount),
                "exchange_rate": str(q.exchange_rate), "rate_source": q.rate_source,
                "rate_date": q.rate_date, "source_buy_spread_bps": q.source_buy_spread_bps,
                "destination_sell_spread_bps": q.destination_sell_spread_bps,
                "expires_at": q.expires_at}

    @app.post("/admin/v1/fundings", response_model=OperationOut, dependencies=[Admin], tags=["admin"], status_code=201)
    def funding(body: FundingIn, session: Db, idempotency_key: IdemKey = None):
        def execute():
            target = session.scalar(select(Account).where(Account.id == body.account_id, Account.client_id.is_not(None)))
            if not target:
                raise BankError("account_not_found", "Account not found", 404)
            rows = lock_accounts(session, [target.id, "system-" + target.currency])
            target, system = rows[target.id], rows["system-" + target.currency]
            require_open(target)
            operation = Operation(kind="funding", destination_account_id=target.id, source_amount=body.amount,
                                  destination_amount=body.amount, source_currency=target.currency,
                                  destination_currency=target.currency, description=body.description)
            return post(session, operation, [(system, -body.amount), (target, body.amount)])
        result, _ = idempotent(session, "admin", idempotency_key, {"route": "funding", **body.model_dump(mode="json")}, execute)
        return result

    @app.post("/api/v1/transfers", response_model=OperationOut, tags=["transfers"], status_code=201)
    def transfer(body: TransferIn, client_id: ClientId, session: Db, request: Request, idempotency_key: IdemKey = None):
        delay = 0

        def execute():
            nonlocal delay
            source = own_account(session, body.source_account_id, client_id)
            target = destination(session, body.destination_account_number)
            if source.id == target.id:
                raise BankError("same_account", "Source and destination must differ")
            ids = [source.id, target.id]
            fx = source.currency != target.currency
            if fx:
                ids += ["system-" + source.currency, "system-" + target.currency]
            locked = lock_accounts(session, ids)
            source, target = locked[source.id], locked[target.id]
            require_open(source)
            require_open(target)
            if source.balance < body.amount:
                raise BankError("insufficient_funds", "Insufficient available balance", 409)
            rate, received = None, body.amount
            q = None
            if fx or body.quote_id:
                if not body.quote_id:
                    raise BankError("quote_required", "Create a conversion quote before a cross-currency transfer", 422)
                q = session.scalar(select(Quote).where(Quote.id == body.quote_id, Quote.client_id == client_id).with_for_update())
                if not q:
                    raise BankError("quote_not_found", "Quote not found", 404)
                if q.source_account_id != source.id or q.destination_account_id != target.id or q.source_amount != body.amount:
                    raise BankError("quote_mismatch", "Quote does not match the transfer", 409)
                if q.used:
                    raise BankError("quote_used", "Quote already executed", 409)
                if q.expires_at <= now():
                    raise BankError("quote_expired", "Quote expired; request a new quote", 409)
                q.used = True
                rate, received = q.exchange_rate, q.destination_amount
            if request.app.state.test_mode:
                scenario = session.scalar(select(Scenario).where(Scenario.client_id == client_id,
                    Scenario.idempotency_key == idempotency_key, Scenario.consumed.is_(False)).with_for_update())
                if scenario:
                    scenario.consumed = True
                    if scenario.mode == "reject_before":
                        # Consume the one-shot failure with no monetary writes.
                        if q:
                            q.used = False
                        session.commit()
                        raise BankError("simulated_rejection", "Test rejection before execution; retry with the same key", 503)
                    delay = scenario.delay_seconds
            operation = Operation(kind="exchange" if fx and source.client_id == target.client_id else "transfer",
                                  source_account_id=source.id, destination_account_id=target.id,
                                  source_amount=body.amount, destination_amount=received, source_currency=source.currency,
                                  destination_currency=target.currency, exchange_rate=rate, quote_id=q.id if q else None,
                                  description=body.description)
            movements = [(source, -body.amount), (target, received)]
            if fx:
                movements += [(locked["system-" + source.currency], body.amount), (locked["system-" + target.currency], -received)]
            return post(session, operation, movements)

        result, replayed = idempotent(session, client_id, idempotency_key,
                                    {"route": "transfer", **body.model_dump(mode="json")}, execute)
        if delay and not replayed:
            time.sleep(delay)  # After commit: a lost HTTP response must be safely retryable.
        return result

    def visible_operations(client_id):
        owned = select(Account.id).where(Account.client_id == client_id)
        return select(Operation).where(or_(Operation.source_account_id.in_(owned), Operation.destination_account_id.in_(owned)))

    @app.get("/api/v1/operations", response_model=OperationPage, tags=["operations"])
    def operations(client_id: ClientId, session: Db, limit: Limit = 50, offset: Offset = 0):
        query = visible_operations(client_id)
        rows = session.scalars(query.order_by(Operation.created_at.desc(), Operation.id).limit(limit).offset(offset))
        return {"items": [operation_out(o) for o in rows], "limit": limit, "offset": offset,
                "total": session.scalar(select(func.count()).select_from(query.subquery()))}

    @app.get("/api/v1/operations/{operation_id}", response_model=OperationOut, tags=["operations"])
    def operation(operation_id: str, client_id: ClientId, session: Db):
        op = session.scalar(visible_operations(client_id).where(Operation.id == operation_id))
        if not op:
            raise BankError("operation_not_found", "Operation not found", 404)
        return operation_out(op)

    @app.get("/api/v1/accounts/{account_id}/statement", response_model=StatementOut, tags=["statements"])
    def statement(account_id: str, client_id: ClientId, session: Db,
                  from_time: datetime | None = None, to_time: datetime | None = None,
                  limit: Limit = 50, offset: Offset = 0):
        account = own_account(session, account_id, client_id)
        start = from_time or datetime(1970, 1, 1, tzinfo=timezone.utc)
        end = to_time or now()
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise BankError("invalid_period", "Use timezone-aware timestamps with from_time < to_time", 422)
        # A single SQL statement reads all entries and operations from one MVCC snapshot.
        # Summary and page are derived from that snapshot, never from the live balance.
        rows = session.execute(select(Entry, Operation).join(Operation, Entry.operation_id == Operation.id)
                   .where(Entry.account_id == account.id, Entry.created_at < end)
                   .order_by(Entry.created_at, Entry.id)).all()
        opening = sum((e.amount for e, _ in rows if e.created_at < start), Decimal("0"))
        period = [(e, o) for e, o in rows if e.created_at >= start]
        incoming = sum((e.amount for e, _ in period if e.amount > 0), Decimal("0"))
        outgoing = -sum((e.amount for e, _ in period if e.amount < 0), Decimal("0"))
        return {"account_id": account.id, "currency": account.currency, "from_time": start, "to_time": end,
                "opening_balance": money(opening), "closing_balance": money(opening + incoming - outgoing),
                "total_incoming": money(incoming), "total_outgoing": money(outgoing), "total": len(period),
                "items": [{"amount": money(e.amount), "direction": "incoming" if e.amount > 0 else "outgoing",
                           "operation": operation_out(o)} for e, o in period[offset:offset + limit]],
                "limit": limit, "offset": offset}

    def require_test(request):
        if not request.app.state.test_mode:
            raise BankError("test_mode_disabled", "Test administration is disabled", 403)

    @app.post("/admin/v1/test/scenarios", response_model=ScenarioOut, dependencies=[Admin], tags=["test administration"], status_code=201)
    def scenario(body: ScenarioIn, session: Db, request: Request):
        require_test(request)
        if not session.get(Client, body.client_id):
            raise BankError("client_not_found", "Client not found", 404)
        row = Scenario(**body.model_dump())
        session.add(row)
        session.commit()
        return {"id": row.id, **body.model_dump()}

    @app.post("/admin/v1/test/reset", dependencies=[Admin], tags=["test administration"], status_code=204)
    def reset(body: ResetIn, session: Db, request: Request):
        require_test(request)
        tables = ", ".join('"' + name + '"' for name in Base.metadata.tables)
        session.execute(text("TRUNCATE TABLE " + tables + " RESTART IDENTITY CASCADE"))
        initialize(session)
        return Response(status_code=204)

    return app


app = create_app()
