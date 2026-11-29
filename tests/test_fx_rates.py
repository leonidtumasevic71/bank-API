from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest

from app.fx_rates import parse_nbrb_rates
from app.service import calculate, BankError


class FakeSession:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self, query):
        return self.rows


class NbrbRateTests(unittest.TestCase):
    def test_nbrb_scale_is_normalized_to_one_currency_unit(self):
        payload = [
            {"Cur_Abbreviation": "USD", "Cur_OfficialRate": 3.0, "Cur_Scale": 1, "Date": "2026-11-27T00:00:00"},
            {"Cur_Abbreviation": "RUB", "Cur_OfficialRate": 3.6, "Cur_Scale": 100, "Date": "2026-11-27T00:00:00"},
            {"Cur_Abbreviation": "EUR", "Cur_OfficialRate": 3.4, "Cur_Scale": 1, "Date": "2026-11-27T00:00:00"},
        ]
        rates, rate_date = parse_nbrb_rates(payload, today=date(2026, 11, 29))
        self.assertEqual(rates["BYN"], Decimal("1"))
        self.assertEqual(rates["USD"], Decimal("3.0"))
        self.assertEqual(rates["RUB"], Decimal("0.036"))
        self.assertEqual(rate_date, date(2026, 11, 27))

    def test_nbrb_parser_rejects_missing_currency(self):
        with self.assertRaisesRegex(ValueError, "missing required currencies"):
            parse_nbrb_rates([], today=date(2026, 11, 29))

    def test_cross_rate_uses_byn_base_and_buy_sell_spreads(self):
        fetched = datetime.now(timezone.utc)
        rows = [
            SimpleNamespace(currency="USD", byn_per_unit=Decimal("3.0000000000"),
                             source="nbrb", fetched_at=fetched,
                             cashless_buy_spread_bps=50, cashless_sell_spread_bps=50),
            SimpleNamespace(currency="RUB", byn_per_unit=Decimal("0.0360000000"),
                             source="nbrb", fetched_at=fetched,
                             cashless_buy_spread_bps=50, cashless_sell_spread_bps=50),
        ]
        source = SimpleNamespace(currency="USD")
        target = SimpleNamespace(currency="RUB")
        rate, received = calculate(FakeSession(rows), source, target, Decimal("10.00"))
        expected = (Decimal("3") * Decimal("0.995") / (Decimal("0.036") * Decimal("1.005")))
        self.assertEqual(rate, expected.quantize(Decimal("0.0000000000000001")))
        self.assertEqual(received, Decimal("825.04"))

    def test_same_currency_quote_stays_one_to_one(self):
        source = SimpleNamespace(currency="USD")
        target = SimpleNamespace(currency="USD")
        rate, received = calculate(FakeSession([]), source, target, Decimal("10.00"))
        self.assertEqual(rate, Decimal("1.0000000000000000"))
        self.assertEqual(received, Decimal("10.00"))

    def test_cross_currency_fails_closed_without_official_rates(self):
        source = SimpleNamespace(currency="USD")
        target = SimpleNamespace(currency="RUB")
        with self.assertRaises(BankError) as context:
            calculate(FakeSession([]), source, target, Decimal("10.00"))
        self.assertEqual(context.exception.code, "fx_rate_unavailable")


if __name__ == "__main__":
    unittest.main()
