"""Explicit migration/bootstrap entrypoint; imports never mutate database state."""
import argparse
import json
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.database import make_database
from app.service import initialize


def migrate():
    command.upgrade(Config("alembic.ini"), "head")
    engine, factory = make_database()
    with factory() as session:
        initialize(session)
    engine.dispose()


def seed(output, api_url="http://127.0.0.1:8000"):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    if not os.getenv("BANK_ADMIN_KEY"):
        raise RuntimeError("Set BANK_ADMIN_KEY before seeding")
    destination = Path(output)
    if destination.exists():
        raise RuntimeError("Credentials file already exists; choose a new output path")

    def api(method, path, headers, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(api_url.rstrip("/") + path, data=data, method=method,
                          headers={**headers, "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"Demo seed API request failed with HTTP {exc.code}") from None

    admin = {"X-Admin-Key": os.environ["BANK_ADMIN_KEY"]}
    credentials = {"clients": []}
    for name in ["ИП Альфа (демо)", "ИП Бета (демо)"]:
        client = api("POST", "/admin/v1/clients", admin, {"name": name})
        client["accounts"] = []
        for currency in ("RUB", "BYN", "USD", "EUR"):
            account = api("POST", "/api/v1/accounts", {"X-API-Key": client["api_key"]},
                          {"currency": currency, "name": currency + " demo"})
            client["accounts"].append(account)
            api("POST", "/admin/v1/fundings",
                {**admin, "Idempotency-Key": f"seed-{client['id']}-{currency}"},
                {"account_id": account["id"], "amount": "10000.00", "description": "Демонстрационный капитал"})
        credentials["clients"].append(client)
    first, second = credentials["clients"]
    source = first["accounts"][0]
    headers = {"X-API-Key": first["api_key"]}
    payment = {"source_account_id": source["id"], "destination_account_number": second["accounts"][0]["number"],
               "amount": "1250.00", "description": "Демо: оплата поставщику"}
    api("POST", "/api/v1/transfers", {**headers, "Idempotency-Key": "seed-payment"}, payment)
    exchange = {"source_account_id": source["id"], "destination_account_number": first["accounts"][2]["number"], "amount": "900.00"}
    quote = api("POST", "/api/v1/quotes", headers, exchange)
    api("POST", "/api/v1/transfers", {**headers, "Idempotency-Key": "seed-exchange"},
        {**exchange, "quote_id": quote["id"], "description": "Демо: покупка USD"})
    for client in credentials["clients"]:
        client["accounts"] = api("GET", "/api/v1/accounts", {"X-API-Key": client["api_key"]})["items"]
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(credentials, handle, ensure_ascii=False, indent=2)
    print("Demo clients created. Credentials saved locally (not printed).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["migrate", "serve", "seed"])
    parser.add_argument("--output", default="demo-credentials.json")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    migrate()
    if args.action == "serve":
        if not os.getenv("BANK_ADMIN_KEY"):
            raise RuntimeError("BANK_ADMIN_KEY is required")
        import uvicorn
        uvicorn.run("app.main:app", host="0.0.0.0", port=8000, access_log=False)
    elif args.action == "seed":
        seed(args.output, args.api_url)


if __name__ == "__main__":
    main()
