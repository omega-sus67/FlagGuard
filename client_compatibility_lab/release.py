"""Snapshot and apply a release of standard flags in one cloned environment."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx

from .existing_flagsmith import get_environment, list_features, state, writable_state
from .flagsmith_lab import LabError, LabHTTPError, json_bytes
from .models import digest


def feature_env(env, feature_id):
    return replace(env, feature_id=feature_id)


def native_dependency(edge):
    try:
        segment = edge["segment"]
        if not segment["is_system"]:
            raise LabError("Custom flag-reference segments are not supported")
        prerequisite = edge["prerequisite"]["name"]
        rules = segment["rules"]
        if len(rules) != 1 or rules[0]["type"] != "ANY" or rules[0].get("rules"):
            raise LabError("Unsupported prerequisite segment rule")
        conditions = rules[0]["conditions"]
        if len(conditions) != 1:
            raise LabError("Unsupported prerequisite segment rule")
        condition = conditions[0]
        if (
            condition["property"] != f"$.flags[{json.dumps(prerequisite)}].enabled"
            or condition["operator"] != "NOT_EQUAL"
            or condition["value"] != "true"
        ):
            raise LabError("Unsupported prerequisite segment rule")
        return edge["feature"]["name"], prerequisite
    except (KeyError, TypeError, IndexError) as error:
        raise LabError("Malformed flag dependency edge") from error


def edges(lab, env, feature_id, direction):
    result = lab.request(
        "GET", f"{env.environment_path}features/{feature_id}/{direction}/"
    )
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise LabError(f"Malformed flag {direction} response")
    for edge in result["results"]:
        yield native_dependency(edge)


def scope(lab, envs, index, selected):
    names = set(selected)
    pending = list(selected)
    while pending:
        name = pending.pop()
        for env in envs:
            for direction in ("dependencies", "dependents"):
                for dependent, prerequisite in edges(lab, env, index[name], direction):
                    for related in (dependent, prerequisite):
                        if related not in index:
                            raise LabError(f"Unknown dependency flag {related!r}")
                        if related not in names:
                            names.add(related)
                            pending.append(related)
    return sorted(names)


def snapshot(lab, env, index, selected, tracked):
    flags = {}
    for name in tracked:
        feature = feature_env(env, index[name])
        raw = state(lab, feature)
        data = lab.request(
            "GET", f"{env.environment_path}features/{feature.feature_id}/dependencies/"
        )
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise LabError(f"Malformed dependencies for {name}")
        prerequisites = {}
        for edge in data["results"]:
            try:
                dependent, prerequisite = native_dependency(edge)
                if dependent != name or prerequisite not in tracked:
                    raise LabError(f"Dependency scope changed for {name}")
                segment_id = edge["segment"]["id"]
                if (
                    prerequisite in prerequisites
                    or segment_id in prerequisites.values()
                ):
                    raise LabError(f"Duplicate dependency for {name}")
                prerequisites[prerequisite] = segment_id
            except (KeyError, TypeError) as error:
                raise LabError(f"Malformed dependency for {name}") from error
        system_ids = set(prerequisites.values())
        seen, priorities, system_rows, ordinary = set(), set(), {}, []
        default = raw["environment_default"]
        if default.get("variants"):
            raise LabError(f"Multivariate flag {name!r} is unsupported")
        for item in raw["segment_overrides"]:
            segment_id = item["segment"]["id"]
            priority = item["priority"]
            if segment_id in seen or priority in priorities:
                raise LabError(f"Duplicate segment or priority for {name}")
            seen.add(segment_id)
            priorities.add(priority)
            if item.get("variants"):
                raise LabError(f"Multivariate flag {name!r} is unsupported")
            if segment_id in system_ids:
                if item["enabled"]:
                    raise LabError(f"Invalid prerequisite override for {name}")
                system_rows[segment_id] = priority
            else:
                segment = lab.request(
                    "GET", f"/api/v1/projects/{env.project_id}/segments/{segment_id}/"
                )
                if segment.get("managed_by"):
                    raise LabError(f"Unsupported managed segment override for {name}")
                ordinary.append((priority, segment_id, item))
        if set(system_rows) != system_ids:
            raise LabError(f"Missing prerequisite override for {name}")
        if (
            system_rows
            and ordinary
            and max(system_rows.values()) >= min(row[0] for row in ordinary)
        ):
            raise LabError(
                f"Prerequisites do not precede ordinary overrides for {name}"
            )
        ordinary.sort(key=lambda row: (row[0], row[1]))
        flags[name] = {
            "id": index[name],
            "environment_default": {
                "enabled": default["enabled"],
                "value": default["value"],
            },
            "ordinary_overrides": [
                {
                    "segment_id": segment_id,
                    "rank": rank,
                    "enabled": item["enabled"],
                    "value": item["value"],
                }
                for rank, (_, segment_id, item) in enumerate(ordinary)
            ],
            "prerequisites": sorted(prerequisites),
        }
    graph = {name: set(item["prerequisites"]) for name, item in flags.items()}
    for name, dependencies in graph.items():
        if name in dependencies or any(graph[dep] for dep in dependencies):
            raise LabError(f"Invalid or nested dependency graph at {name}")
    return {"project_id": env.project_id, "selected_flags": selected, "flags": flags}


def relevant_segments(lab, project_id, snapshots, envs):
    ids = {
        item["segment_id"]
        for snap in snapshots
        for flag in snap["flags"].values()
        for item in flag["ordinary_overrides"]
    }

    ordinary = {}
    for segment_id in sorted(ids):
        item = lab.request(
            "GET", f"/api/v1/projects/{project_id}/segments/{segment_id}/"
        )
        ordinary[str(segment_id)] = {
            key: item.get(key)
            for key in ("id", "name", "project", "feature", "rules", "managed_by")
        }
    native = {}
    for env, snap in zip(envs, snapshots, strict=True):
        for flag in snap["flags"].values():
            result = lab.request(
                "GET", f"{env.environment_path}features/{flag['id']}/dependencies/"
            )
            for edge in result["results"]:
                if not edge["segment"]["is_system"]:
                    raise LabError("Custom flag-reference segments are not supported")
                key = str(edge["segment"]["id"])
                value = edge["segment"]
                if key in native and json_bytes(native[key]) != json_bytes(value):
                    raise LabError("A shared prerequisite rule changed")
                native[key] = value
    return {"ordinary": ordinary, "native": native}


def flag_changes(before, after):
    labels = (
        ("environment_default", "default"),
        ("ordinary_overrides", "segment overrides"),
        ("prerequisites", "prerequisites"),
    )
    return {
        name: [
            label
            for key, label in labels
            if json_bytes(before["flags"][name][key])
            != json_bytes(after["flags"][name][key])
        ]
        for name in before["flags"]
    }


def operations(before, after):
    removals, additions, updates = [], [], []
    for name in before["selected_flags"]:
        left, right = before["flags"][name], after["flags"][name]
        for prerequisite in sorted(
            set(left["prerequisites"]) - set(right["prerequisites"])
        ):
            removals.append(
                {
                    "action": "remove_dependency",
                    "flag": name,
                    "prerequisite": prerequisite,
                }
            )
        for prerequisite in sorted(
            set(right["prerequisites"]) - set(left["prerequisites"])
        ):
            additions.append(
                {"action": "add_dependency", "flag": name, "prerequisite": prerequisite}
            )
        if json_bytes(
            [left["environment_default"], left["ordinary_overrides"]]
        ) != json_bytes([right["environment_default"], right["ordinary_overrides"]]):
            updates.append({"action": "update_flag", "flag": name})
    return removals + additions + updates


def project_document(baseline, candidate, selected_ids):
    projected = deepcopy(baseline)

    def selected(item):
        return item["feature"]["id"] in selected_ids

    projected["feature_states"] = [
        item for item in projected["feature_states"] if not selected(item)
    ] + [deepcopy(item) for item in candidate["feature_states"] if selected(item)]
    candidate_segments = {item["id"]: item for item in candidate["project"]["segments"]}
    clone_segments = {item["id"]: item for item in projected["project"]["segments"]}
    for segment_id, segment in clone_segments.items():
        other = candidate_segments.get(segment_id, {})
        segment["feature_states"] = [
            item for item in segment["feature_states"] if not selected(item)
        ] + [
            deepcopy(item) for item in other.get("feature_states", []) if selected(item)
        ]
    for segment_id, segment in candidate_segments.items():
        if segment_id not in clone_segments:
            entries = [
                deepcopy(item) for item in segment["feature_states"] if selected(item)
            ]
            if entries:
                projected["project"]["segments"].append(
                    {**deepcopy(segment), "feature_states": entries}
                )
    return projected


class Release:
    """Track snapshots, per-flag revisions and durable mutation records."""

    def __init__(
        self,
        lab,
        source,
        candidate,
        env,
        index,
        selected,
        tracked,
        baseline,
        desired,
        segments,
        output,
    ):
        self.lab = lab
        self.source = source
        self.candidate = candidate
        self.env = env
        self.index = index
        self.selected = selected
        self.tracked = tracked
        self.baseline = baseline
        self.desired = desired
        self.segments = segments
        self.output = Path(output)
        self.current = deepcopy(baseline)
        self.revisions = {
            name: lab.live_revision(feature_env(env, index[name])) for name in tracked
        }
        self.journal = []
        self.uncertain = False
        self.changed = False
        self.save_journal()

    def save_journal(self):
        path = self.output / "operations.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(
            json_bytes(
                {
                    "environment": {
                        "id": self.env.id,
                        "name": self.env.name,
                        "project_id": self.env.project_id,
                    },
                    "operations": self.journal,
                }
            )
            + b"\n"
        )
        temporary.replace(path)

    def read(self, env):
        if scope(self.lab, [env], self.index, self.tracked) != self.tracked:
            raise LabError("The flag dependency scope changed unexpectedly")
        return snapshot(self.lab, env, self.index, self.selected, self.tracked)

    def verify_segments(self):
        actual = relevant_segments(
            self.lab,
            self.env.project_id,
            [self.baseline, self.desired],
            [self.source, self.candidate],
        )
        if json_bytes(actual) != json_bytes(self.segments):
            raise LabError("A shared segment definition changed")

    def verify_inputs(self):
        features = {
            item["name"]: item for item in list_features(self.lab, self.env.project_id)
        }
        for name in self.tracked:
            item = features.get(name)
            if (
                item is None
                or item["id"] != self.index[name]
                or item.get("type") != "STANDARD"
                or item.get("multivariate_options")
            ):
                raise LabError(f"The project flag {name} changed or is unsupported")
        for env, expected, label in (
            (self.source, self.baseline, "source"),
            (self.candidate, self.desired, "candidate"),
        ):
            if json_bytes(self.read(env)) != json_bytes(expected):
                raise LabError(f"The {label} environment changed during the rehearsal")
        self.verify_segments()

    def verify(self):
        if json_bytes(self.read(self.env)) != json_bytes(self.current):
            raise LabError("The rehearsal configuration changed unexpectedly")
        for name, revision in self.revisions.items():
            live = self.lab.live_revision(feature_env(self.env, self.index[name]))
            if live != revision:
                raise LabError(
                    f"The rehearsal revision for {name} changed unexpectedly"
                )
        self.verify_segments()

    def checkpoint(self, expected):
        self.verify()
        if json_bytes(self.current) != json_bytes(expected):
            raise LabError("The rehearsal snapshot does not match the expected release")
        result = {
            "snapshot_sha256": digest(json_bytes(expected)),
            "state_sha256": digest(json_bytes(expected)),
            "verified": True,
            "flags": deepcopy(self.revisions),
        }
        if len(self.selected) == len(self.tracked) == 1:
            name = self.selected[0]
            result.update(self.revisions[name])
            if self.journal and self.journal[-1]["status"] == "confirmed":
                result["previous_version_uuid"] = self.journal[-1]["before_uuid"]
        return result

    def apply(self, target, phase):
        self.verify()
        for op in operations(self.current, target):
            self.verify()
            name = op["flag"]
            before = deepcopy(self.current)
            after = deepcopy(before)
            value = after["flags"][name]
            if op["action"] == "remove_dependency":
                value["prerequisites"].remove(op["prerequisite"])
            elif op["action"] == "add_dependency":
                value["prerequisites"].append(op["prerequisite"])
                value["prerequisites"].sort()
            else:
                value["environment_default"] = deepcopy(
                    target["flags"][name]["environment_default"]
                )
                value["ordinary_overrides"] = deepcopy(
                    target["flags"][name]["ordinary_overrides"]
                )
            env = feature_env(self.env, self.index[name])
            previous = self.revisions[name]
            record = {
                **op,
                "phase": phase,
                "status": "intent",
                "before_uuid": previous["uuid"],
                "after_uuid": None,
                "before": before["flags"][name],
                "after": after["flags"][name],
            }
            self.journal.append(record)
            self.save_journal()
            try:
                if op["action"] in ("remove_dependency", "add_dependency"):
                    path = (
                        f"{env.environment_path}features/{env.feature_id}/dependencies/"
                        f"{self.index[op['prerequisite']]}/"
                    )
                    method = "DELETE" if op["action"] == "remove_dependency" else "POST"
                    self.lab.request(method, path)
                else:
                    current_raw = state(self.lab, env)
                    dep_result = self.lab.request(
                        "GET",
                        f"{env.environment_path}features/{env.feature_id}/dependencies/",
                    )
                    system_ids = {
                        item["segment"]["id"] for item in dep_result["results"]
                    }
                    system_priorities = [
                        item["priority"]
                        for item in current_raw["segment_overrides"]
                        if item["segment"]["id"] in system_ids
                    ]
                    first_priority = max(system_priorities, default=-1) + 1
                    desired = value
                    payload = {
                        "environment_default": desired["environment_default"],
                        "segment_overrides": [
                            {
                                "segment": {"id": row["segment_id"]},
                                "priority": first_priority + row["rank"],
                                "enabled": row["enabled"],
                                "value": row["value"],
                            }
                            for row in desired["ordinary_overrides"]
                        ],
                    }
                    self.lab.request("PUT", env.feature_path, writable_state(payload))
            except LabHTTPError as error:
                if 400 <= error.status < 500:
                    try:
                        self.verify()
                    except Exception:
                        self.uncertain = True
                        record["status"] = "ambiguous"
                        self.save_journal()
                        raise
                    record["status"] = "rejected"
                    self.save_journal()
                    raise LabError(
                        f"{phase} rejected for {name} (HTTP {error.status})"
                    ) from error
                self.uncertain = True
                record["status"] = "ambiguous"
                self.save_journal()
                raise LabError(
                    f"{phase} outcome uncertain for {name} (HTTP {error.status})"
                ) from error
            except httpx.RequestError as error:
                # The server may still commit after a timeout. Only a linked,
                # fully observed result can be attributed to this request.
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    try:
                        self.confirm(op, after, previous, record)
                    except (LabError, httpx.HTTPError):
                        sleep(0.25)
                    else:
                        break
                else:
                    self.uncertain = True
                    record["status"] = "ambiguous"
                    self.save_journal()
                    raise LabError(f"{phase} outcome uncertain for {name}") from error
                continue
            except Exception as error:
                # Any unexpected exception after the request is prepared may
                # leave the server-side outcome unknown.
                self.uncertain = True
                record["status"] = "ambiguous"
                self.save_journal()
                raise LabError(f"{phase} outcome uncertain for {name}") from error
            try:
                self.confirm(op, after, previous, record)
            except Exception:
                self.uncertain = True
                record["status"] = "ambiguous"
                self.save_journal()
                raise
        self.verify()

    def confirm(self, op, expected, previous, record):
        name = op["flag"]
        env = feature_env(self.env, self.index[name])
        live = self.lab.live_revision(env)
        details = self.lab.request(
            "GET", f"/api/v1/environment-feature-versions/{live['uuid']}/"
        )
        if (
            live["uuid"] == previous["uuid"]
            or details["previous_version_uuid"] != previous["uuid"]
        ):
            raise LabError(f"Unexpected revision following {op['action']} for {name}")
        if json_bytes(self.read(self.env)) != json_bytes(expected):
            raise LabError(
                f"Unexpected configuration following {op['action']} for {name}"
            )
        for other, revision in self.revisions.items():
            if (
                other != name
                and self.lab.live_revision(feature_env(self.env, self.index[other]))
                != revision
            ):
                raise LabError(
                    f"The rehearsal revision for {other} changed unexpectedly"
                )
        self.verify_segments()
        self.current = expected
        self.revisions[name] = live
        self.changed = True
        record["status"] = "confirmed"
        record["after_uuid"] = live["uuid"]
        self.save_journal()


def prepare_release(lab, source_key, candidate_key, names, output, report):
    if not names or any(not name.strip() or name != name.strip() for name in names):
        raise LabError("Provide at least one non-empty flag name")
    if len(set(names)) != len(names):
        raise LabError("Flag names must not be repeated")
    selected = sorted(names)
    if source_key == candidate_key:
        raise LabError("Choose different source and candidate environments")
    source_info = lab.request("GET", f"/api/v1/environments/{source_key}/")
    candidate_info = lab.request("GET", f"/api/v1/environments/{candidate_key}/")
    if source_info["project"] != candidate_info["project"]:
        raise LabError(
            "Source and candidate environments must belong to the same project"
        )
    project_id = source_info["project"]
    features = list(list_features(lab, project_id))
    index = {item["name"]: item["id"] for item in features}
    if len(index) != len(features):
        raise LabError("Project has duplicate flag names")
    missing = sorted(set(selected) - set(index))
    if missing:
        raise LabError("Unknown flags: " + ", ".join(missing))
    for item in features:
        if item["name"] in selected and item.get("type") != "STANDARD":
            raise LabError(f"Unsupported flag type for {item['name']}")
    source = get_environment(lab, source_key, index[selected[0]])
    candidate = get_environment(lab, candidate_key, index[selected[0]])
    tracked = scope(lab, [source, candidate], index, selected)
    for item in features:
        if item["name"] in tracked and (
            item.get("type") != "STANDARD" or item.get("multivariate_options")
        ):
            raise LabError(f"Unsupported or multivariate flag {item['name']}")
    baseline = snapshot(lab, source, index, selected, tracked)
    desired = snapshot(lab, candidate, index, selected, tracked)
    missing_flags = [
        name
        for name in tracked
        if name not in selected
        and json_bytes(baseline["flags"][name]) != json_bytes(desired["flags"][name])
    ]
    if missing_flags:
        differences = flag_changes(baseline, desired)
        descriptions = [
            f"{name} ({', '.join(differences[name])})" for name in missing_flags
        ]
        raise LabError(
            "Additional changed dependency flags must be selected: "
            + ", ".join(descriptions)
        )
    if not operations(baseline, desired):
        raise LabError("The selected flags have the same state in both environments")
    segments = relevant_segments(
        lab, project_id, [baseline, desired], [source, candidate]
    )
    report.update(
        schema_version=2,
        selected_flags=selected,
        tracked_flags=tracked,
        source={"name": source.name, "project_id": project_id},
        candidate={"name": candidate.name},
        revisions={},
        recovery={"status": "NOT_NEEDED"},
    )
    if len(selected) == 1:
        report["flag"] = selected[0]
    clone = lab.request(
        "POST",
        f"{source.environment_path}clone/",
        {
            "name": f"FlagGuard rehearsal {uuid4().hex[:8]}",
            "clone_feature_states_async": False,
        },
    )
    env = get_environment(lab, clone["api_key"], index[selected[0]])
    report.update(environment=env.name, flagsmith_dashboard=env.dashboard)
    deadline = monotonic() + 20
    while lab.request("GET", env.environment_path)["is_creating"]:
        if monotonic() >= deadline:
            raise LabError("Flagsmith clone did not finish")
        sleep(0.25)
    if json_bytes(snapshot(lab, env, index, selected, tracked)) != json_bytes(baseline):
        raise LabError("The cloned flags differ from the source snapshot")
    lab.enable_versioning(env)
    if json_bytes(snapshot(lab, env, index, selected, tracked)) != json_bytes(baseline):
        raise LabError("The cloned flags changed while enabling versioning")
    release = Release(
        lab,
        source,
        candidate,
        env,
        index,
        selected,
        tracked,
        baseline,
        desired,
        segments,
        output,
    )
    release.verify_inputs()
    report["revisions"]["baseline"] = release.checkpoint(baseline)
    return release
