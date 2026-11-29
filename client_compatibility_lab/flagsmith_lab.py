import json
import os
from dataclasses import dataclass
from fcntl import LOCK_EX, flock
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .models import Candidate, Override, digest

LAB_EMAIL = "client-lab@example.test"
LAB_ORGANISATION = "Client Compatibility Lab"


class LabError(Exception):
    """A lab setup or execution failure."""


class LabHTTPError(LabError):
    """A management API request was rejected."""

    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class FlagEnvironment:
    id: int
    key: str
    name: str
    project_id: int
    feature_id: int
    dashboard: str

    @property
    def environment_path(self) -> str:
        return f"/api/v1/environments/{self.key}/"

    @property
    def feature_path(self) -> str:
        return f"/api/__future__/environments/{self.key}/features/{self.feature_id}/"

    @property
    def versions_path(self) -> str:
        return f"/api/v1/environments/{self.id}/features/{self.feature_id}/versions/"


def json_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8")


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
            raise LabHTTPError(
                f"Flagsmith {method} returned HTTP {response.status_code}{detail}",
                response.status_code,
            )
        return response.json() if response.content else None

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
        collection_path = path
        while path:
            result = self.request("GET", path)
            items = result["results"] if isinstance(result, dict) else result
            for item in items:
                if item["name"] == name and all(
                    item.get(key) == value for key, value in fields.items()
                ):
                    return item
            next_url = result.get("next") if isinstance(result, dict) else None
            if next_url:
                parts = urlsplit(next_url)
                path = parts.path + (f"?{parts.query}" if parts.query else "")
            else:
                path = None
        return self.request("POST", collection_path, {"name": name, **fields})

    def prepare(self, label: str, flag: str) -> FlagEnvironment:
        organisation = self.find_or_create("/api/v1/organisations/", LAB_ORGANISATION)
        project = self.find_or_create(
            "/api/v1/projects/",
            LAB_ORGANISATION,
            organisation=organisation["id"],
        )
        label = f"{label[:42]} {uuid4().hex[:8]}"
        environment = self.request(
            "POST",
            "/api/v1/environments/",
            {"name": label, "project": project["id"]},
        )
        project_url = f"/api/v1/projects/{project['id']}"
        feature = self.find_or_create(
            f"{project_url}/features/",
            flag,
            type="STANDARD",
        )
        key = environment["api_key"]
        return FlagEnvironment(
            id=environment["id"],
            key=key,
            name=environment["name"],
            project_id=project["id"],
            feature_id=feature["id"],
            dashboard=f"{self.base_url}/project/{project['id']}/environment/{key}/features",
        )

    def create_segment(self, environment: FlagEnvironment, override: Override) -> dict:
        rule = override.rule
        conditions = [
            {
                "operator": "GREATER_THAN_INCLUSIVE",
                "property": rule.trait,
                "value": f"{rule.value}:semver",
            }
        ]
        if override.percentage is not None:
            conditions.append(
                {
                    "operator": "PERCENTAGE_SPLIT",
                    "property": "$.identity.key",
                    "value": str(override.percentage),
                }
            )
        path = f"/api/v1/projects/{environment.project_id}/segments/"
        segment = self.request(
            "POST",
            path,
            {
                "name": environment.name,
                "rules": [{"type": "ALL", "conditions": conditions}],
            },
        )
        return self.verify_segment(
            environment,
            {
                "id": segment["id"],
                "name": environment.name,
                "conditions": conditions,
            },
        )

    def verify_segment(self, environment: FlagEnvironment, segment: dict) -> dict:
        readback = self.request(
            "GET",
            f"/api/v1/projects/{environment.project_id}/segments/{segment['id']}/",
        )
        rules = readback["rules"]
        keys = ("operator", "property", "value")
        if (
            readback["name"] != segment["name"]
            or len(rules) != 1
            or rules[0]["type"] != "ALL"
            or rules[0].get("rules")
            or [{key: item[key] for key in keys} for item in rules[0]["conditions"]]
            != segment["conditions"]
        ):
            raise LabError(
                "The Flagsmith segment readback differs from the candidate rule"
            )
        return segment

    @classmethod
    def candidate_state(cls, candidate: Candidate, segment: dict | None = None) -> dict:
        expected = {
            "environment_default": cls.state(candidate.enabled, candidate.default),
            "segment_overrides": [],
        }
        if candidate.override is not None and segment is not None:
            expected["segment_overrides"].append(
                {
                    "segment": {"id": segment["id"]},
                    "priority": 0,
                    **cls.state(candidate.enabled, candidate.override.payload),
                }
            )
        return expected

    def read_state(self, environment: FlagEnvironment) -> dict:
        readback = self.request("GET", environment.feature_path)
        for state in [readback["environment_default"], *readback["segment_overrides"]]:
            if state.pop("variants"):
                raise LabError("The flag unexpectedly has multivariate values")
        return readback

    def write_state(self, environment: FlagEnvironment, expected: dict) -> None:
        self.request("PUT", environment.feature_path, expected)
        if self.read_state(environment) != expected:
            raise LabError("The Flagsmith flag readback differs from the candidate")

    def enable_versioning(self, environment: FlagEnvironment) -> None:
        path = environment.environment_path
        if self.request("GET", path)["use_v2_feature_versioning"]:
            return
        self.request("POST", f"{path}enable-v2-versioning/")
        deadline = monotonic() + 15
        while monotonic() < deadline:
            if self.request("GET", path)["use_v2_feature_versioning"]:
                return
            sleep(0.25)
        raise LabError("Flagsmith did not enable feature versioning")

    def live_revision(self, environment: FlagEnvironment) -> dict:
        versions = self.request("GET", f"{environment.versions_path}?is_live=true")
        if not versions["results"]:
            raise LabError("Flagsmith did not return a published version")
        current = versions["results"][0]
        return {"uuid": current["uuid"], "live_from": current["live_from"]}

    def verify_revision(
        self, environment: FlagEnvironment, expected: dict, revision: dict
    ) -> None:
        expected_version = {key: revision[key] for key in ("uuid", "live_from")}
        if (
            self.read_state(environment) != expected
            or self.live_revision(environment) != expected_version
        ):
            raise LabError("The live Flagsmith revision drifted during the rehearsal")

    def publish_revision(
        self,
        environment: FlagEnvironment,
        state: dict,
        previous_uuid: str | None = None,
    ) -> dict:
        before = self.live_revision(environment)
        if previous_uuid is not None and before["uuid"] != previous_uuid:
            raise LabError(
                "An unexpected version is already live. Publication was blocked"
            )
        try:
            self.request("PUT", environment.feature_path, state)
        except httpx.RequestError:
            # A timed-out write may have committed. Read it back instead of publishing twice.
            if (
                self.live_revision(environment) == before
                or self.read_state(environment) != state
            ):
                raise
        revision = self.live_revision(environment)
        if revision["uuid"] == before["uuid"]:
            raise LabError("Flagsmith did not publish a new revision")
        details = self.request(
            "GET", f"/api/v1/environment-feature-versions/{revision['uuid']}/"
        )
        if details["previous_version_uuid"] != before["uuid"]:
            raise LabError(
                "An unexpected version interrupted the Flagsmith revision chain"
            )
        return {
            **revision,
            "previous_version_uuid": details["previous_version_uuid"],
            "state_sha256": digest(json_bytes(state)),
        }

    def seed(self, label: str, candidate: Candidate) -> dict:
        environment = self.prepare(f"Candidate {label}", candidate.flag)
        segment = (
            self.create_segment(environment, candidate.override)
            if candidate.override is not None
            else None
        )
        self.write_state(environment, self.candidate_state(candidate, segment))
        return {
            "key": environment.key,
            "name": environment.name,
            "dashboard": environment.dashboard,
        }

    @staticmethod
    def state(enabled: bool, payload: dict) -> dict:
        return {
            "enabled": enabled,
            "value": {
                "type": "string",
                "value": json_bytes(payload).decode("utf-8"),
            },
        }
