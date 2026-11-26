import json
import os
from fcntl import LOCK_EX, flock
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx

from .models import Candidate

LAB_EMAIL = "client-lab@example.test"
LAB_ORGANISATION = "Client Compatibility Lab"


class LabError(Exception):
    """A lab setup or execution failure."""


class FlagsmithLab:
    def __init__(self, base_url: str, state_dir: Path):
        self.base_url = base_url.rstrip("/")
        self.password_file = state_dir / "flagsmith-password"
        self.client = httpx.Client(base_url=self.base_url, timeout=15)

    def __enter__(self):
        self.password_file.parent.mkdir(parents=True, exist_ok=True)
        self.lock = self.password_file.with_name("setup.lock").open("a")
        flock(self.lock, LOCK_EX)
        return self

    def __exit__(self, *_):
        try:
            self.client.close()
        finally:
            self.lock.close()

    def request(self, method: str, path: str, payload=None):
        response = self.client.request(method, path, json=payload)
        if not response.is_success:
            detail = ""
            if not path.startswith("/api/v1/auth/") and response.headers.get(
                "content-type", ""
            ).startswith("application/json"):
                detail = f" ({response.text[:300]})"
            raise LabError(
                f"Flagsmith {method} {path} returned HTTP {response.status_code}{detail}"
            )
        return response.json()

    def connect(self) -> None:
        state = self.request("GET", "/version/")["self_hosted_data"]
        if not self.password_file.exists():
            if state["has_users"]:
                raise LabError(
                    "This Flagsmith instance has users but the lab password file is missing. Use a fresh dedicated stack or restore the lab password file."
                )
            with open(
                self.password_file,
                "x",
                opener=lambda path, flags: os.open(path, flags, 0o600),
            ) as password:
                password.write(token_urlsafe(32))

        credentials = {
            "email": LAB_EMAIL,
            "password": self.password_file.read_text().strip(),
        }
        if not state["has_users"]:
            self.request(
                "POST",
                "/api/v1/auth/users/",
                {
                    **credentials,
                    "re_password": credentials["password"],
                    "first_name": "Client",
                    "last_name": "Lab",
                    "superuser": True,
                },
            )
        token = self.request("POST", "/api/v1/auth/login/", credentials)["key"]
        self.client.headers["Authorization"] = f"Token {token}"

    def find_or_create(self, path: str, name: str, **fields):
        items = self.request("GET", path)
        if isinstance(items, dict):
            items = items["results"]
        for item in items:
            if item["name"] == name and all(
                item.get(key) == value for key, value in fields.items()
            ):
                return item
        return self.request("POST", path, {"name": name, **fields})

    def seed(self, label: str, candidate: Candidate) -> dict:
        organisation = self.find_or_create("/api/v1/organisations/", LAB_ORGANISATION)
        project = self.find_or_create(
            "/api/v1/projects/",
            LAB_ORGANISATION,
            organisation=organisation["id"],
        )
        label = f"Candidate {label[:32]} {uuid4().hex[:8]}"
        environment = self.request(
            "POST",
            "/api/v1/environments/",
            {"name": label, "project": project["id"]},
        )
        project_url = f"/api/v1/projects/{project['id']}"
        feature = self.find_or_create(
            f"{project_url}/features/",
            candidate.flag,
            type="STANDARD",
        )
        environment_key = environment["api_key"]
        feature_path = (
            f"/api/__future__/environments/{environment_key}/features/{feature['id']}/"
        )
        expected = {
            "environment_default": self.state(candidate.enabled, candidate.default),
            "segment_overrides": [],
        }
        if candidate.override is not None:
            rule = candidate.override.rule
            condition = {
                "operator": "GREATER_THAN_INCLUSIVE",
                "property": rule.trait,
                "value": f"{rule.value}:semver",
            }
            segment = self.request(
                "POST",
                f"{project_url}/segments/",
                {"name": label, "rules": [{"type": "ALL", "conditions": [condition]}]},
            )
            expected["segment_overrides"].append(
                {
                    "segment": {"id": segment["id"]},
                    "priority": 0,
                    **self.state(candidate.enabled, candidate.override.payload),
                }
            )
            segment_readback = self.request(
                "GET", f"{project_url}/segments/{segment['id']}/"
            )
            rules = segment_readback["rules"]
            if (
                len(rules) != 1
                or rules[0]["type"] != "ALL"
                or rules[0].get("rules")
                or len(rules[0]["conditions"]) != 1
                or any(
                    rules[0]["conditions"][0][key] != value
                    for key, value in condition.items()
                )
            ):
                raise LabError(
                    "The Flagsmith segment readback differs from the candidate rule"
                )

        self.request("PUT", feature_path, expected)
        readback = self.request("GET", feature_path)
        for state in [readback["environment_default"], *readback["segment_overrides"]]:
            if state.pop("variants"):
                raise LabError("The candidate unexpectedly has multivariate values")
        if readback != expected:
            raise LabError("The Flagsmith flag readback differs from the candidate")
        return {
            "key": environment_key,
            "name": environment["name"],
            "dashboard": f"{self.base_url}/project/{project['id']}/environment/{environment_key}/features",
        }

    @staticmethod
    def state(enabled: bool, payload: dict) -> dict:
        return {
            "enabled": enabled,
            "value": {
                "type": "string",
                "value": json.dumps(payload, sort_keys=True, allow_nan=False),
            },
        }
