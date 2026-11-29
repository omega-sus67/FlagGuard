"""A checkout whose pricing depends on a group of Flagsmith flags."""

import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from flagsmith import Flagsmith
from pydantic import BaseModel

sdk = Flagsmith(
    environment_key=os.environ["FLAGSMITH_ENVIRONMENT_KEY"],
    api_url=os.environ["FLAGSMITH_API_URL"],
    request_timeout_seconds=5,
)
version = os.environ["FLAGGUARD_APP_VERSION"]
app = FastAPI()
quotes = {}
receipts = {}
lock = Lock()


class Order(BaseModel):
    quote_id: str


def evaluate(identity):
    flags = sdk.get_identity_flags(identity, {"app_version": version}, transient=True)
    checkout = flags.get_flag("checkout_v2").enabled
    payments = flags.get_flag("payments_v2").enabled
    policy = flags.get_flag("quote_policy").value
    if policy not in ("honor", "honor-v2", "reprice"):
        raise HTTPException(502, "Unknown quote policy")
    return checkout, payments, policy


def price(checkout, payments, policy):
    return 3199 if checkout and payments and policy in ("honor-v2", "reprice") else 2899


@app.get("/")
def health():
    return {"status": "ready"}


@app.get("/checkout")
def checkout():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.post("/api/quotes")
def create_quote(x_lab_identity: str = Header()):
    checkout_enabled, payments, policy = evaluate(x_lab_identity)
    total = price(checkout_enabled, payments, policy)
    quote_id = uuid4().hex
    with lock:
        quotes[quote_id] = (x_lab_identity, total)
    return {"quote_id": quote_id, "total_cents": total, "checkout_v2": checkout_enabled}


@app.post("/api/orders")
def order(order: Order, x_lab_identity: str = Header()):
    with lock:
        quote = quotes.get(order.quote_id)
        if quote is None or quote[0] != x_lab_identity:
            raise HTTPException(404, "Quote not found")
        if order.quote_id in receipts:
            return receipts[order.quote_id]
    checkout_enabled, payments, policy = evaluate(x_lab_identity)
    total = (
        price(checkout_enabled, payments, policy) if policy == "reprice" else quote[1]
    )
    receipt = {"quoted_cents": quote[1], "charged_cents": total}
    with lock:
        return receipts.setdefault(order.quote_id, receipt)
