"""Standalone checkout sample that uses the Flagsmith Python SDK."""

import json
import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithClientError
from pydantic import BaseModel, ConfigDict

CLIENT_VERSION = "2.0.0"
if os.environ.get("FLAGGUARD_APP_VERSION", CLIENT_VERSION) != CLIENT_VERSION:
    raise RuntimeError(f"This sample client requires --version {CLIENT_VERSION}")

sdk = Flagsmith(
    environment_key=os.environ["FLAGSMITH_ENVIRONMENT_KEY"],
    api_url=os.environ["FLAGSMITH_API_URL"],
    request_timeout_seconds=5,
)
app = FastAPI()
assets = Path(__file__).resolve().parent
quotes = {}
receipts = {}
lock = Lock()


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote_id: str


def evaluate(identity, version):
    try:
        flag = sdk.get_identity_flags(
            identity, {"app_version": version}, transient=True
        ).get_flag("checkout_release_config")
        if not flag.enabled:
            raise ValueError("Flag is disabled")
        config = json.loads(flag.value)
        if not isinstance(config, dict):
            raise TypeError("Flag value must be an object")
        return {
            "identity": identity,
            "app_version": version,
            "targeting_reason": flag.reason,
            "config": config,
        }
    except (FlagsmithClientError, TypeError, ValueError) as error:
        raise HTTPException(502, "Could not evaluate the checkout flag") from error


def fee(config):
    delivery = config.get("delivery")
    value = (
        delivery.get("fee_cents")
        if isinstance(delivery, dict)
        else config.get("delivery_fee_cents")
    )
    if type(value) is not int or not 0 <= value <= 2**53 - 2401:
        raise HTTPException(502, "Invalid delivery fee")
    return value


@app.get("/")
def health():
    return {"status": "ready"}


@app.get("/builds/current/")
def checkout():
    return FileResponse(assets / "index.html")


@app.get("/builds/current/build.js")
def build():
    return FileResponse(assets / "build.js", media_type="text/javascript")


@app.post("/api/quotes", status_code=201)
def create_quote(x_lab_identity: str = Header(), x_client_version: str = Header()):
    evaluation = evaluate(x_lab_identity, x_client_version)
    cents = fee(evaluation["config"])
    quote_id = uuid4().hex
    with lock:
        quotes[quote_id] = (x_lab_identity, x_client_version, cents)
    return JSONResponse(
        {
            "quote_id": quote_id,
            "basket_cents": 2400,
            "fee_cents": cents,
            "total_cents": 2400 + cents,
            "evaluation": evaluation,
        },
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/orders", status_code=201)
def place_order(
    order: Order, x_lab_identity: str = Header(), x_client_version: str = Header()
):
    with lock:
        quote = quotes.get(order.quote_id)
        if quote is None or quote[:2] != (x_lab_identity, x_client_version):
            raise HTTPException(404, "Quote not found")
        if order.quote_id in receipts:
            return JSONResponse(receipts[order.quote_id])
    evaluation = evaluate(x_lab_identity, x_client_version)
    config = evaluation["config"]
    if config.get("quote_policy") == "hold":
        cents = quote[2]
    elif config.get("quote_policy") == "reprice":
        cents = fee(config)
    else:
        raise HTTPException(502, "Unknown quote policy")
    with lock:
        receipt = receipts.setdefault(
            order.quote_id,
            {
                "order_id": uuid4().hex,
                "quote_id": order.quote_id,
                "quoted_total_cents": 2400 + quote[2],
                "charged_fee_cents": cents,
                "charged_total_cents": 2400 + cents,
                "evaluation": evaluation,
            },
        )
    return JSONResponse(receipt, status_code=201, headers={"Cache-Control": "no-store"})
