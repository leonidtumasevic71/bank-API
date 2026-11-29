"""Official NBRB exchange-rate ingestion and strict freshness checks."""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen

from sqlalchemy import select

from app.models import Rate, now
from app.service import BankError

logger = logging.getLogger(__name__)

SUPPORTED_CURRENCIES = ("RUB", "BYN", "USD", "EUR")
DEFAULT_NBRB_URL = "https://api.nbrb.by/exrates/rates?periodicity=0"


def _env_int(name: str, default: int, *, minimum: int = 0, maximum: int = 10000) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def parse_nbrb_rates(payload: object, *, today: date | None = None) -> tuple[dict[str, Decimal], date]:
    """Parse NBRB rates and normalize Cur_OfficialRate by Cur_Scale."""
    if not isinstance(payload, list):
        raise ValueError("NBRB response must be a JSON array")

    parsed: dict[str, Decimal] = {"BYN": Decimal("1")}
    dates: list[date] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        currency = str(item.get("Cur_Abbreviation", "")).upper()
        if currency not in {"USD", "EUR", "RUB"}:
            continue
        try:
            official = Decimal(str(item["Cur_OfficialRate"]))
            scale = Decimal(str(item["Cur_Scale"]))
            raw_date = str(item["Date"])
            rate_date = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).date()
        except (KeyError, ValueError, InvalidOperation, TypeError) as exc:
            raise ValueError(f"Invalid NBRB rate record for {currency}") from exc
        if not official.is_finite() or not scale.is_finite() or official <= 0 or scale <= 0:
            raise ValueError(f"Invalid official rate or scale for {currency}")
        parsed[currency] = official / scale
        dates.append(rate_date)

    required = {"USD", "EUR", "RUB", "BYN"}
    if set(parsed) != required:
        missing = sorted(required - set(parsed))
        raise ValueError("NBRB response is missing required currencies: " + ", ".join(missing))
    rate_date = min(dates)
    reference_day = today or date.today()
    if rate_date > reference_day + timedelta(days=1):
        raise ValueError("NBRB rate date is unexpectedly in the future")
    max_age = _env_int("FX_MAX_RATE_AGE_DAYS", 7, minimum=1, maximum=31)
    if reference_day - rate_date > timedelta(days=max_age):
        raise ValueError(f"NBRB rates are too old: {rate_date.isoformat()}")
    return parsed, rate_date


def fetch_nbrb_rates() -> tuple[dict[str, Decimal], date]:
    url = os.getenv("NBRB_RATES_URL", DEFAULT_NBRB_URL).strip()
    if not url.startswith("https://api.nbrb.by/"):
        raise RuntimeError("NBRB_RATES_URL must use the official https://api.nbrb.by host")
    timeout = float(os.getenv("FX_RATE_HTTP_TIMEOUT", "5"))
    if timeout <= 0 or timeout > 30:
        raise RuntimeError("FX_RATE_HTTP_TIMEOUT must be between 0 and 30 seconds")
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "FinControlBank/1.0"})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise RuntimeError(f"NBRB returned HTTP {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Could not fetch official NBRB rates: {type(exc).__name__}") from exc
    return parse_nbrb_rates(payload)


def refresh_nbrb_rates(session, *, force: bool = False) -> list[Rate]:
    """Refresh persisted official rates; never silently use stale demo values."""
    source = os.getenv("FX_RATE_SOURCE", "nbrb").strip().lower()
    if source != "nbrb":
        raise BankError("fx_rate_source_invalid", "FX_RATE_SOURCE must be 'nbrb'", 503)

    cache_seconds = _env_int("FX_RATE_CACHE_SECONDS", 300, minimum=0, maximum=86400)
    rows = {row.currency: row for row in session.scalars(select(Rate).with_for_update())}
    required = set(SUPPORTED_CURRENCIES)
    cached_at = [row.fetched_at for row in rows.values() if row.fetched_at is not None]
    cache_fresh = (
        not force
        and set(rows) == required
        and len(cached_at) == len(required)
        and all(row.byn_per_unit is not None and row.source == "nbrb" for row in rows.values())
        and (now() - min(cached_at)).total_seconds() < cache_seconds
    )
    if cache_fresh:
        return [rows[currency] for currency in SUPPORTED_CURRENCIES]

    try:
        values, rate_date = fetch_nbrb_rates()
    except Exception as exc:
        logger.exception("NBRB rate refresh failed")
        raise BankError(
            "fx_rate_unavailable",
            "Не удалось получить актуальные официальные курсы НБРБ. Обмен заблокирован, деньги не списаны.",
            503,
        ) from exc

    fetched_at = now()
    default_buy = _env_int("FX_DEFAULT_BUY_SPREAD_BPS", 50, maximum=5000)
    default_sell = _env_int("FX_DEFAULT_SELL_SPREAD_BPS", 50, maximum=5000)
    cash_buy = _env_int("FX_DEFAULT_CASH_BUY_SPREAD_BPS", 100, maximum=5000)
    cash_sell = _env_int("FX_DEFAULT_CASH_SELL_SPREAD_BPS", 100, maximum=5000)

    for currency in SUPPORTED_CURRENCIES:
        row = rows.get(currency)
        if row is None:
            row = Rate(
                currency=currency,
                source="uninitialized",
                cashless_buy_spread_bps=default_buy,
                cashless_sell_spread_bps=default_sell,
                cash_buy_spread_bps=cash_buy,
                cash_sell_spread_bps=cash_sell,
            )
            session.add(row)
            rows[currency] = row
        is_uninitialized = row.source == "uninitialized"
        row.byn_per_unit = values[currency]
        row.source = "nbrb"
        row.rate_date = rate_date
        row.fetched_at = fetched_at
        row.updated_at = fetched_at
        if currency == "BYN":
            row.cashless_buy_spread_bps = 0
            row.cashless_sell_spread_bps = 0
            row.cash_buy_spread_bps = 0
            row.cash_sell_spread_bps = 0
        elif is_uninitialized:
            row.cashless_buy_spread_bps = default_buy
            row.cashless_sell_spread_bps = default_sell
            row.cash_buy_spread_bps = cash_buy
            row.cash_sell_spread_bps = cash_sell
    session.flush()
    return [rows.get(currency) or session.get(Rate, currency) for currency in SUPPORTED_CURRENCIES]
