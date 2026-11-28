"""Observe remote SDK identity evaluations for a rehearsal."""

import json
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, Request, Response

from .flagsmith_lab import LabError, json_bytes


class EvaluationObserver:
    def __init__(self, base_url: str, environment_key: str, flag: str):
        self.environment_key = environment_key
        self.flag = flag
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", timeout=10)
        self.events = []
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.add_api_route("/api/v1/identities/", self.identities, methods=["POST"])
        self.app.add_api_route("/api/v1/flags/", self.flags, methods=["GET"])

    async def close(self):
        await self.client.aclose()

    async def identities(self, request: Request):
        return await self.forward(request, "api/v1/identities/")

    async def flags(self, request: Request):
        return await self.forward(request, "api/v1/flags/")

    async def forward(self, request: Request, path: str):
        if request.headers.get("x-environment-key") != self.environment_key:
            return Response("Unknown rehearsal environment", status_code=403)
        body = await request.body()
        headers = {
            "X-Environment-Key": self.environment_key,
            "Accept": request.headers.get("accept", "application/json"),
            "Accept-Encoding": "identity",
        }
        if content_type := request.headers.get("content-type"):
            headers["Content-Type"] = content_type
        for key, value in request.headers.items():
            if (
                key.startswith(("x-flagsmith-", "flagsmith-application-"))
                or key == "user-agent"
            ):
                headers[key] = value
        try:
            upstream = await self.client.request(
                request.method,
                path,
                params=request.query_params,
                content=body,
                headers=headers,
            )
        except httpx.HTTPError:
            return Response("Flagsmith upstream is unavailable", status_code=502)

        event = {
            "time": datetime.now(UTC).isoformat(),
            "method": request.method,
            "path": request.url.path,
            "http_status": upstream.status_code,
        }
        if path.endswith("identities/"):
            try:
                payload = json.loads(body)
                event["identity"] = payload["identifier"]
                event["traits"] = {
                    trait["trait_key"]: trait.get("trait_value")
                    for trait in payload.get("traits", [])
                }
                flags = upstream.json()["flags"]
                selected = next(
                    (item for item in flags if item["feature"]["name"] == self.flag),
                    None,
                )
                if selected is not None:
                    event["flag"] = {
                        "name": self.flag,
                        "enabled": selected["enabled"],
                        "value": selected["feature_state_value"],
                        "reason": selected.get("reason"),
                    }
            except (ValueError, TypeError, KeyError):
                event["parse_error"] = "Could not parse the SDK identity evaluation"
        self.events.append(event)
        response_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower()
            in {"content-type", "cache-control", "x-flagsmith-updated-at"}
        }
        return Response(
            upstream.content, status_code=upstream.status_code, headers=response_headers
        )

    def require_evaluation(
        self, start: int, identity: str, traits: dict, expected: dict
    ):
        events = self.events[start:]
        matched = [
            event
            for event in events
            if event.get("identity") == identity
            and all(
                key in event.get("traits", {})
                and json_bytes(event["traits"][key]) == json_bytes(value)
                for key, value in traits.items()
            )
        ]
        if not matched:
            raise LabError(
                "No app Flagsmith identity evaluation matched this journey. "
                "Check the app's SDK URL, identity, traits, and caching."
            )
        for event in matched:
            flag = event.get("flag", {})
            if event["http_status"] != 200 or any(
                json_bytes(flag.get(key)) != json_bytes(expected[key])
                for key in ("name", "enabled", "value")
            ):
                raise LabError("The app received an unexpected Flagsmith evaluation")
        return matched
