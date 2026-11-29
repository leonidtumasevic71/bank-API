"""Replace hard-coded RUB rates with official NBRB BYN rates and FX spread metadata.

Revision ID: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    # The old values (RUB=1, BYN=30, USD=90, EUR=100) were demo RUB-based
    # coefficients. They are not convertible into trustworthy NBRB rates.
    op.alter_column("rates", "rub_per_unit", new_column_name="byn_per_unit",
                    existing_type=sa.Numeric(precision=24, scale=10), nullable=True)
    # The initial migration used an unnamed CHECK; PostgreSQL names it rates_rub_per_unit_check.
    op.drop_constraint("rates_rub_per_unit_check", "rates", type_="check")
    op.execute("UPDATE rates SET byn_per_unit = NULL")
    op.create_check_constraint(
        "ck_rates_byn_per_unit_positive",
        "rates",
        "byn_per_unit IS NULL OR byn_per_unit > 0",
    )
    op.add_column("rates", sa.Column("source", sa.String(length=20), nullable=False,
                                     server_default="uninitialized"))
    op.add_column("rates", sa.Column("rate_date", sa.Date(), nullable=True))
    op.add_column("rates", sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("rates", sa.Column("cashless_buy_spread_bps", sa.Integer(), nullable=False,
                                     server_default="50"))
    op.add_column("rates", sa.Column("cashless_sell_spread_bps", sa.Integer(), nullable=False,
                                     server_default="50"))
    op.add_column("rates", sa.Column("cash_buy_spread_bps", sa.Integer(), nullable=False,
                                     server_default="100"))
    op.add_column("rates", sa.Column("cash_sell_spread_bps", sa.Integer(), nullable=False,
                                     server_default="100"))
    op.create_check_constraint("ck_rates_cashless_buy_spread_bps", "rates",
                               "cashless_buy_spread_bps BETWEEN 0 AND 5000")
    op.create_check_constraint("ck_rates_cashless_sell_spread_bps", "rates",
                               "cashless_sell_spread_bps BETWEEN 0 AND 5000")
    op.create_check_constraint("ck_rates_cash_buy_spread_bps", "rates",
                               "cash_buy_spread_bps BETWEEN 0 AND 5000")
    op.create_check_constraint("ck_rates_cash_sell_spread_bps", "rates",
                               "cash_sell_spread_bps BETWEEN 0 AND 5000")

    op.add_column("quotes", sa.Column("rate_source", sa.String(length=20), nullable=True))
    op.add_column("quotes", sa.Column("rate_date", sa.Date(), nullable=True))
    op.add_column("quotes", sa.Column("source_buy_spread_bps", sa.Integer(), nullable=True))
    op.add_column("quotes", sa.Column("destination_sell_spread_bps", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("quotes", "destination_sell_spread_bps")
    op.drop_column("quotes", "source_buy_spread_bps")
    op.drop_column("quotes", "rate_date")
    op.drop_column("quotes", "rate_source")
    op.drop_constraint("ck_rates_cash_sell_spread_bps", "rates", type_="check")
    op.drop_constraint("ck_rates_cash_buy_spread_bps", "rates", type_="check")
    op.drop_constraint("ck_rates_cashless_sell_spread_bps", "rates", type_="check")
    op.drop_constraint("ck_rates_cashless_buy_spread_bps", "rates", type_="check")
    op.drop_column("rates", "cash_sell_spread_bps")
    op.drop_column("rates", "cash_buy_spread_bps")
    op.drop_column("rates", "cashless_sell_spread_bps")
    op.drop_column("rates", "cashless_buy_spread_bps")
    op.drop_column("rates", "fetched_at")
    op.drop_column("rates", "rate_date")
    op.drop_column("rates", "source")
    op.drop_constraint("ck_rates_byn_per_unit_positive", "rates", type_="check")
    # Restore legacy placeholder coefficients only for a schema downgrade.
    op.execute("""
        UPDATE rates SET byn_per_unit = CASE currency
            WHEN 'RUB' THEN 1 WHEN 'BYN' THEN 30 WHEN 'USD' THEN 90 WHEN 'EUR' THEN 100
        END
    """)
    op.alter_column("rates", "byn_per_unit", new_column_name="rub_per_unit",
                    existing_type=sa.Numeric(precision=24, scale=10), nullable=False)
    op.create_check_constraint("rates_rub_per_unit_check", "rates", "rub_per_unit > 0")
