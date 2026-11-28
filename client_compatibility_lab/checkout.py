from dataclasses import dataclass
from threading import Lock
from uuid import uuid4

from fastapi import Header, HTTPException
from fastapi.responses import JSONResponse
from flagsmith import Flagsmith

from .gateway import build_app, resolve_flag
from .models import Input, RehearsalManifest

BASKET_CENTS = 2400
QUOTE_PATH = "/api/quotes"
ORDER_PATH = "/api/orders"


class OrderInput(Input):
    quote_id: str


@dataclass(frozen=True)
class Quote:
    identity: str
    version: str | None
    fee_cents: int


def delivery_fee(config: dict) -> int:
    if "delivery" in config:
        delivery = config["delivery"]
        fee = delivery.get("fee_cents") if isinstance(delivery, dict) else None
    else:
        fee = config.get("delivery_fee_cents")
    if type(fee) is not int or not 0 <= fee <= 2**53 - 1 - BASKET_CENTS:
        raise HTTPException(502, "Flagsmith config has an invalid delivery fee")
    return fee


def create_checkout(
    sdk: Flagsmith,
    flag: str,
    manifest: RehearsalManifest,
    builds: dict[str, dict[str, bytes]],
):
    app = build_app(manifest, builds)
    quotes: dict[str, Quote] = {}
    receipts: dict[str, dict] = {}
    lock = Lock()

    def evaluate(identity: str, version: str | None) -> dict:
        config, reason = resolve_flag(sdk, flag, identity, version)
        return {
            "identity": identity,
            "app_version": version,
            "targeting_reason": reason,
            "config": config,
        }

    @app.post(QUOTE_PATH, status_code=201)
    def create_quote(
        x_lab_identity: str = Header(),
        x_client_version: str | None = Header(default=None),
    ):
        evaluation = evaluate(x_lab_identity, x_client_version)
        fee = delivery_fee(evaluation["config"])
        quote_id = uuid4().hex
        with lock:
            quotes[quote_id] = Quote(x_lab_identity, x_client_version, fee)
        return JSONResponse(
            {
                "quote_id": quote_id,
                "basket_cents": BASKET_CENTS,
                "fee_cents": fee,
                "total_cents": BASKET_CENTS + fee,
                "evaluation": evaluation,
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.post(ORDER_PATH, status_code=201)
    def place_order(
        order: OrderInput,
        x_lab_identity: str = Header(),
        x_client_version: str | None = Header(default=None),
    ):
        with lock:
            quote = quotes.get(order.quote_id)
            if quote is None or (quote.identity, quote.version) != (
                x_lab_identity,
                x_client_version,
            ):
                raise HTTPException(404, "Quote not found")
            if receipt := receipts.get(order.quote_id):
                return JSONResponse(receipt, headers={"Cache-Control": "no-store"})

        evaluation = evaluate(x_lab_identity, x_client_version)
        config = evaluation["config"]
        policy = config.get("quote_policy")
        if policy == "hold":
            fee = quote.fee_cents
        elif policy == "reprice":
            fee = delivery_fee(config)
        else:
            raise HTTPException(502, "Flagsmith config has an unknown quote policy")

        with lock:
            if receipt := receipts.get(order.quote_id):
                return JSONResponse(receipt, headers={"Cache-Control": "no-store"})
            receipt = {
                "order_id": uuid4().hex,
                "quote_id": order.quote_id,
                "quoted_total_cents": BASKET_CENTS + quote.fee_cents,
                "charged_fee_cents": fee,
                "charged_total_cents": BASKET_CENTS + fee,
                "evaluation": evaluation,
            }
            receipts[order.quote_id] = receipt
        return JSONResponse(
            receipt, status_code=201, headers={"Cache-Control": "no-store"}
        )

    return app
