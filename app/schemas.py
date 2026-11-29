from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

Currency = Literal["RUB", "BYN", "USD", "EUR"]
def decimal_string(value):
    if not isinstance(value, str):
        raise ValueError("Use a decimal string, not a JSON number")
    return value


Money = Annotated[Decimal, BeforeValidator(decimal_string, json_schema_input_type=str), Field(gt=0, le=Decimal("1000000000000"), max_digits=24, decimal_places=2)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClientIn(Input):
    name: str = Field(min_length=1, max_length=200)


class AccountIn(Input):
    currency: Currency
    name: str = Field(default="Расчётный счёт", min_length=1, max_length=200)


class FundingIn(Input):
    account_id: str
    amount: Money
    description: str = Field(default="Тестовое пополнение", max_length=500)


class QuoteIn(Input):
    source_account_id: str
    destination_account_number: str = Field(min_length=1, max_length=40)
    amount: Money


class TransferIn(QuoteIn):
    quote_id: str | None = None
    description: str = Field(default="", max_length=500)


class RatesIn(Input):
    """Administrative manual override; values are BYN per one currency unit."""
    rates: dict[Currency, Annotated[Decimal, BeforeValidator(decimal_string, json_schema_input_type=str), Field(ge=Decimal("0.000001"), le=Decimal("1000000"), max_digits=24, decimal_places=10)]]

    @field_validator("rates")
    @classmethod
    def rates_nonempty(cls, value):
        if not value:
            raise ValueError("Rates must be nonempty")
        return value


class FxPoliciesIn(Input):
    cashless_buy_spread_bps: dict[Currency, int] = Field(default_factory=dict)
    cashless_sell_spread_bps: dict[Currency, int] = Field(default_factory=dict)
    cash_buy_spread_bps: dict[Currency, int] = Field(default_factory=dict)
    cash_sell_spread_bps: dict[Currency, int] = Field(default_factory=dict)

    @field_validator(
        "cashless_buy_spread_bps", "cashless_sell_spread_bps",
        "cash_buy_spread_bps", "cash_sell_spread_bps",
    )
    @classmethod
    def validate_spreads(cls, value):
        if any(not 0 <= spread <= 5000 for spread in value.values()):
            raise ValueError("Spread must be between 0 and 5000 basis points")
        return value


class ScenarioIn(Input):
    client_id: str
    idempotency_key: str = Field(min_length=1, max_length=128)
    mode: Literal["reject_before", "delay_after"]
    delay_seconds: int = Field(default=0, ge=0, le=10)


class ResetIn(Input):
    confirmation: Literal["RESET TEST BANK"]


class AccountOut(BaseModel):
    id: str
    number: str
    name: str
    currency: Currency
    status: Literal["open", "closed"]
    balance: str
    created_at: datetime
    closed_at: datetime | None


class OperationOut(BaseModel):
    id: str
    kind: str
    status: Literal["completed"] = "completed"
    source_account_id: str | None
    destination_account_id: str
    source_amount: str
    destination_amount: str
    source_currency: Currency
    destination_currency: Currency
    exchange_rate: str | None
    quote_id: str | None
    description: str
    created_at: datetime


class QuoteOut(BaseModel):
    id: str
    source_account_id: str
    destination_account_number: str
    source_currency: Currency
    destination_currency: Currency
    source_amount: str
    destination_amount: str
    exchange_rate: str
    rate_source: str | None = None
    rate_date: date | None = None
    source_buy_spread_bps: int | None = None
    destination_sell_spread_bps: int | None = None
    expires_at: datetime


class ClientOut(BaseModel):
    id: str
    name: str
    created_at: datetime


class ClientCreated(BaseModel):
    id: str
    name: str
    api_key: str
    key_id: str


class KeyCreated(BaseModel):
    id: str
    api_key: str


class Page(BaseModel):
    total: int
    limit: int
    offset: int


class AccountPage(Page):
    items: list[AccountOut]


class RecipientAccountOut(BaseModel):
    """Minimal public transfer details; deliberately excludes balance and account ID."""
    number: str
    name: str
    currency: Currency


class RecipientOut(BaseModel):
    name: str
    accounts: list[RecipientAccountOut]


class RecipientPage(Page):
    items: list[RecipientOut]


class ClientPage(Page):
    items: list[ClientOut]


class OperationPage(Page):
    items: list[OperationOut]


class RateOut(BaseModel):
    currency: Currency
    byn_per_unit: str | None
    bank_buy_byn_per_unit: str | None
    bank_sell_byn_per_unit: str | None
    cashless_buy_spread_bps: int
    cashless_sell_spread_bps: int
    cash_buy_spread_bps: int
    cash_sell_spread_bps: int
    source: str
    rate_date: date | None
    fetched_at: datetime | None
    updated_at: datetime


class RatesOut(BaseModel):
    base_currency: Literal["BYN"]
    source: Literal["nbrb"]
    items: list[RateOut]


class FxPoliciesOut(BaseModel):
    updated: list[Currency]


class StatementItem(BaseModel):
    amount: str
    direction: Literal["incoming", "outgoing"]
    operation: OperationOut


class StatementOut(Page):
    account_id: str
    currency: Currency
    from_time: datetime
    to_time: datetime
    opening_balance: str
    closing_balance: str
    total_incoming: str
    total_outgoing: str
    items: list[StatementItem]


class RatesUpdated(BaseModel):
    updated: list[Currency]


class ScenarioOut(ScenarioIn):
    id: str


class HealthOut(BaseModel):
    status: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    fields: list[dict] | None = None


class ErrorOut(BaseModel):
    error: ErrorDetail
