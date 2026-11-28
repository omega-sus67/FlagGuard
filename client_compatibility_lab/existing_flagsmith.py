"""Read existing Flagsmith environments and publish to an isolated clone."""

from copy import deepcopy
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .flagsmith_lab import FlagEnvironment, LabError, json_bytes
from .models import digest


def authenticate(lab, management_key: str | None):
    if management_key:
        lab.client.headers["Authorization"] = f"Api-Key {management_key}"
    else:
        lab.connect()


def inspect_project(lab, project_id: int):
    project = lab.request("GET", f"/api/v1/projects/{project_id}/")
    environments = list_items(lab, f"/api/v1/environments/?project={project_id}")
    features = list_features(lab, project_id)
    return {
        "project": {"id": project["id"], "name": project["name"]},
        "environments": [
            {"name": env["name"], "sdk_key": env["api_key"]} for env in environments
        ],
        "flags": [
            {"name": feature["name"], "id": feature["id"]} for feature in features
        ],
    }


def list_features(lab, project_id: int):
    yield from list_items(lab, f"/api/v1/projects/{project_id}/features/")


def list_items(lab, path: str):
    while path:
        result = lab.request("GET", path)
        if isinstance(result, list):
            yield from result
            return
        yield from result["results"]
        if next_url := result.get("next"):
            parts = urlsplit(next_url)
            path = parts.path + (f"?{parts.query}" if parts.query else "")
        else:
            path = None


def get_environment(lab, key: str, feature_id: int):
    item = lab.request("GET", f"/api/v1/environments/{key}/")
    return FlagEnvironment(
        id=item["id"],
        key=key,
        name=item["name"],
        project_id=item["project"],
        feature_id=feature_id,
        dashboard=f"{lab.base_url}/project/{item['project']}/environment/{key}/features",
    )


def state(lab, env: FlagEnvironment):
    return lab.request("GET", env.feature_path)


def writable_state(value: dict):
    result = deepcopy(value)
    for entry in [result["environment_default"], *result["segment_overrides"]]:
        if not entry.get("variants"):
            entry.pop("variants", None)
    return result


def dependencies(lab, env: FlagEnvironment):
    return lab.request(
        "GET", f"{env.environment_path}features/{env.feature_id}/dependencies/"
    )


def prepare_existing(lab, source_key: str, candidate_key: str, flag: str, report: dict):
    if source_key == candidate_key:
        raise LabError("Choose different source and candidate environments")
    source_info = lab.request("GET", f"/api/v1/environments/{source_key}/")
    candidate_info = lab.request("GET", f"/api/v1/environments/{candidate_key}/")
    if source_info["project"] != candidate_info["project"]:
        raise LabError(
            "Source and candidate environments must belong to the same project"
        )
    matches = [
        item
        for item in list_features(lab, source_info["project"])
        if item["name"] == flag
    ]
    if len(matches) != 1:
        raise LabError(f"Could not find exactly one flag named {flag!r} in the project")
    feature_id = matches[0]["id"]
    source = get_environment(lab, source_key, feature_id)
    candidate = get_environment(lab, candidate_key, feature_id)
    baseline_state = state(lab, source)
    candidate_state = state(lab, candidate)
    for snapshot in (baseline_state, candidate_state):
        entries = [snapshot["environment_default"], *snapshot["segment_overrides"]]
        if any(entry.get("variants") for entry in entries):
            raise LabError("Multivariate flags are not supported by run-existing yet")
    if baseline_state == candidate_state:
        raise LabError("The selected flag has the same state in both environments")
    if dependencies(lab, source) != dependencies(lab, candidate):
        raise LabError(
            "Flag dependencies differ between source and candidate environments"
        )
    report.update(
        flag=flag,
        source={"name": source.name, "project_id": source.project_id},
        candidate={"name": candidate.name},
        revisions={},
        recovery={"status": "NOT_NEEDED"},
        cases={},
    )
    clone = lab.request(
        "POST",
        f"{source.environment_path}clone/",
        {
            "name": f"FlagGuard rehearsal {uuid4().hex[:8]}",
            "clone_feature_states_async": False,
        },
    )
    report["environment"] = clone["name"]
    report["flagsmith_dashboard"] = (
        f"{lab.base_url}/project/{source.project_id}/environment/{clone['api_key']}/features"
    )
    env = get_environment(lab, clone["api_key"], feature_id)
    report.update(environment=env.name, flagsmith_dashboard=env.dashboard)
    deadline = monotonic() + 20
    while lab.request("GET", env.environment_path)["is_creating"]:
        if monotonic() >= deadline:
            raise LabError("Flagsmith clone did not finish")
        sleep(0.25)
    if state(lab, env) != baseline_state:
        raise LabError("The cloned flag differs from the source snapshot")
    if dependencies(lab, env) != dependencies(lab, source):
        raise LabError("The cloned flag dependencies differ from the source")
    lab.enable_versioning(env)
    if state(lab, env) != baseline_state:
        raise LabError("The flag changed while enabling versioning")
    revision = lab.live_revision(env)
    revision.update(state_sha256=digest(json_bytes(baseline_state)), verified=True)
    report["revisions"]["baseline"] = revision
    return source, candidate, env, baseline_state, candidate_state


def verify_snapshot(lab, env: FlagEnvironment, expected: dict, revision: dict):
    observed = lab.live_revision(env)
    if observed != {key: revision[key] for key in ("uuid", "live_from")}:
        raise LabError("The rehearsal revision changed unexpectedly")
    if state(lab, env) != expected:
        raise LabError("The rehearsal flag state changed unexpectedly")


def publish_snapshot(lab, env: FlagEnvironment, previous: dict, desired: dict):
    before = lab.live_revision(env)
    if before["uuid"] != previous["uuid"]:
        raise LabError("The rehearsal revision changed before publication")
    try:
        lab.request("PUT", env.feature_path, writable_state(desired))
    except httpx.RequestError:
        # A timeout can occur after the server commits. Confirm the exact outcome.
        if lab.live_revision(env) == before or state(lab, env) != desired:
            raise
    after = lab.live_revision(env)
    if after["uuid"] == before["uuid"]:
        raise LabError("Flagsmith did not publish a new revision")
    details = lab.request(
        "GET", f"/api/v1/environment-feature-versions/{after['uuid']}/"
    )
    if details["previous_version_uuid"] != before["uuid"]:
        raise LabError("An unexpected version interrupted the revision chain")
    revision = {
        **after,
        "previous_version_uuid": before["uuid"],
        "state_sha256": digest(json_bytes(desired)),
    }
    verify_snapshot(lab, env, desired, revision)
    revision["verified"] = True
    return revision
