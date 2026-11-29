"""Initial bank schema and immutable balanced ledger.

Revision ID: 0001
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute('\nCREATE TABLE clients (\n\tid VARCHAR(36) NOT NULL, \n\tname VARCHAR(200) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id)\n)\n\n')
    op.execute('\nCREATE TABLE idempotency_records (\n\tid VARCHAR(36) NOT NULL, \n\tprincipal VARCHAR(60) NOT NULL, \n\tkey VARCHAR(128) NOT NULL, \n\trequest_hash VARCHAR(64) NOT NULL, \n\tresponse JSON NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (principal, key)\n)\n\n')
    op.execute("\nCREATE TABLE rates (\n\tcurrency VARCHAR(3) NOT NULL, \n\trub_per_unit NUMERIC(24, 10) NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (currency), \n\tCHECK (rub_per_unit > 0), \n\tCHECK (currency IN ('RUB','BYN','USD','EUR'))\n)\n\n")
    op.execute("\nCREATE TABLE accounts (\n\tid VARCHAR(36) NOT NULL, \n\tclient_id VARCHAR(36), \n\tnumber VARCHAR(40) NOT NULL, \n\tname VARCHAR(200) NOT NULL, \n\tcurrency VARCHAR(3) NOT NULL, \n\tstatus VARCHAR(10) NOT NULL, \n\tbalance NUMERIC(24, 2) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tclosed_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (id), \n\tCHECK (currency IN ('RUB','BYN','USD','EUR')), \n\tCHECK (status IN ('open','closed')), \n\tCHECK (client_id IS NULL OR balance >= 0), \n\tCHECK (status != 'closed' OR balance = 0), \n\tFOREIGN KEY(client_id) REFERENCES clients (id), \n\tUNIQUE (number)\n)\n\n")
    op.execute('CREATE INDEX ix_accounts_client_id ON accounts (client_id)')
    op.execute('\nCREATE TABLE api_keys (\n\tid VARCHAR(36) NOT NULL, \n\tclient_id VARCHAR(36) NOT NULL, \n\tkey_hash VARCHAR(64) NOT NULL, \n\trevoked BOOLEAN NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(client_id) REFERENCES clients (id), \n\tUNIQUE (key_hash)\n)\n\n')
    op.execute('CREATE INDEX ix_api_keys_client_id ON api_keys (client_id)')
    op.execute('\nCREATE TABLE test_scenarios (\n\tid VARCHAR(36) NOT NULL, \n\tclient_id VARCHAR(36) NOT NULL, \n\tidempotency_key VARCHAR(128) NOT NULL, \n\tmode VARCHAR(20) NOT NULL, \n\tdelay_seconds INTEGER NOT NULL, \n\tconsumed BOOLEAN NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (client_id, idempotency_key), \n\tFOREIGN KEY(client_id) REFERENCES clients (id)\n)\n\n')
    op.execute('\nCREATE TABLE quotes (\n\tid VARCHAR(36) NOT NULL, \n\tclient_id VARCHAR(36) NOT NULL, \n\tsource_account_id VARCHAR(36) NOT NULL, \n\tdestination_account_id VARCHAR(36) NOT NULL, \n\tsource_amount NUMERIC(24, 2) NOT NULL, \n\tdestination_amount NUMERIC(24, 2) NOT NULL, \n\texchange_rate NUMERIC(30, 16) NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tused BOOLEAN NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(client_id) REFERENCES clients (id), \n\tFOREIGN KEY(source_account_id) REFERENCES accounts (id), \n\tFOREIGN KEY(destination_account_id) REFERENCES accounts (id)\n)\n\n')
    op.execute('\nCREATE TABLE operations (\n\tid VARCHAR(36) NOT NULL, \n\tkind VARCHAR(20) NOT NULL, \n\tsource_account_id VARCHAR(36), \n\tdestination_account_id VARCHAR(36) NOT NULL, \n\tsource_amount NUMERIC(24, 2) NOT NULL, \n\tdestination_amount NUMERIC(24, 2) NOT NULL, \n\tsource_currency VARCHAR(3) NOT NULL, \n\tdestination_currency VARCHAR(3) NOT NULL, \n\texchange_rate NUMERIC(30, 16), \n\tquote_id VARCHAR(36), \n\tdescription VARCHAR(500) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(source_account_id) REFERENCES accounts (id), \n\tFOREIGN KEY(destination_account_id) REFERENCES accounts (id), \n\tUNIQUE (quote_id), \n\tFOREIGN KEY(quote_id) REFERENCES quotes (id)\n)\n\n')
    op.execute('\nCREATE TABLE ledger_entries (\n\tid VARCHAR(36) NOT NULL, \n\toperation_id VARCHAR(36) NOT NULL, \n\taccount_id VARCHAR(36) NOT NULL, \n\tcurrency VARCHAR(3) NOT NULL, \n\tamount NUMERIC(24, 2) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (amount != 0), \n\tFOREIGN KEY(operation_id) REFERENCES operations (id), \n\tFOREIGN KEY(account_id) REFERENCES accounts (id)\n)\n\n')
    op.execute('CREATE INDEX ix_entries_account_time ON ledger_entries (account_id, created_at, id)')
    op.execute('CREATE INDEX ix_ledger_entries_operation_id ON ledger_entries (operation_id)')
    op.execute("""
    CREATE FUNCTION bank_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'Bank journal is immutable'; END $$;
    CREATE TRIGGER immutable_entries BEFORE UPDATE OR DELETE ON ledger_entries
      FOR EACH ROW EXECUTE FUNCTION bank_immutable();
    CREATE TRIGGER immutable_operations BEFORE UPDATE OR DELETE ON operations
      FOR EACH ROW EXECUTE FUNCTION bank_immutable();

    CREATE FUNCTION bank_check_ledger() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE stored_balance numeric; ledger_balance numeric; account_currency text;
    BEGIN
      IF EXISTS (SELECT 1 FROM ledger_entries WHERE operation_id=NEW.operation_id
                 GROUP BY currency HAVING SUM(amount) <> 0 OR COUNT(*) < 2) THEN
        RAISE EXCEPTION 'Unbalanced bank operation';
      END IF;
      SELECT balance, currency INTO stored_balance, account_currency FROM accounts WHERE id=NEW.account_id;
      SELECT COALESCE(SUM(amount),0) INTO ledger_balance FROM ledger_entries WHERE account_id=NEW.account_id;
      IF stored_balance <> ledger_balance OR account_currency <> NEW.currency THEN
        RAISE EXCEPTION 'Account balance or currency differs from journal';
      END IF;
      RETURN NULL;
    END $$;
    CREATE CONSTRAINT TRIGGER balanced_ledger AFTER INSERT ON ledger_entries
      DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bank_check_ledger();
    """)


def downgrade():
    op.execute("DROP FUNCTION bank_check_ledger() CASCADE")
    op.execute("DROP FUNCTION bank_immutable() CASCADE")
    op.drop_table('ledger_entries')
    op.drop_table('operations')
    op.drop_table('quotes')
    op.drop_table('test_scenarios')
    op.drop_table('api_keys')
    op.drop_table('accounts')
    op.drop_table('rates')
    op.drop_table('idempotency_records')
    op.drop_table('clients')
