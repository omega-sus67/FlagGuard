"""Verify a multi-flag rehearsal artifact before a dry-run promotion."""

import hashlib
import json
import re
import sys
from copy import deepcopy
from itertools import pairwise
from pathlib import Path

import yaml


def encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def render_template(template, variables):
    def substitute(match):
        name = match.group(1)
        require(name in variables, f"Missing remembered value {name}")
        return str(variables[name])

    return re.sub(r"{{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*}}", substitute, template)


def verify_evidence(directory):
    evidence = Path(directory)
    report = json.loads((evidence / "report.json").read_bytes())
    require(
        report.get("schema_version") == 2 and report.get("mode") == "existing",
        "Unsupported report",
    )
    require(
        report["status"] == "PASS" and report["recovery"]["status"] == "VERIFIED",
        "A passing rehearsal and verified recovery are required",
    )
    require(
        report["recovery"].get("management_verified") is True,
        "Management rollback was not verified",
    )
    for filename, key in (
        ("scenario.yml", "scenario_sha256"),
        ("baseline.json", "baseline_sha256"),
        ("candidate.json", "candidate_sha256"),
    ):
        require(
            hashlib.sha256((evidence / filename).read_bytes()).hexdigest()
            == report[key],
            f"Digest mismatch for {filename}",
        )
    baseline = json.loads((evidence / "baseline.json").read_bytes())
    candidate = json.loads((evidence / "candidate.json").read_bytes())
    require(
        encoded(report["change"]["baseline"]) == encoded(baseline)
        and encoded(report["change"]["candidate"]) == encoded(candidate),
        "Report snapshots differ from hashed files",
    )
    selected = report["selected_flags"]
    tracked = report["tracked_flags"]
    require(
        selected == sorted(set(selected))
        and tracked == sorted(set(tracked))
        and set(selected) <= set(tracked),
        "Invalid flag selection",
    )
    for snap in (baseline, candidate):
        require(
            snap["selected_flags"] == selected and sorted(snap["flags"]) == tracked,
            "Snapshot flags do not match release",
        )
    require(
        baseline["project_id"] == candidate["project_id"],
        "Snapshots belong to different projects",
    )
    for name in set(tracked) - set(selected):
        require(
            encoded(baseline["flags"][name]) == encoded(candidate["flags"][name]),
            f"Unselected flag {name} differs",
        )

    journal = json.loads((evidence / "operations.json").read_bytes())["operations"]
    require(
        encoded(journal) == encoded(report["operations"]), "Journal differs from report"
    )
    revisions = report["revisions"]
    for stage, expected_hash in (
        ("baseline", report["baseline_sha256"]),
        ("candidate", report["candidate_sha256"]),
        ("rollback", report["baseline_sha256"]),
    ):
        checkpoint = revisions[stage]
        require(
            checkpoint["verified"] is True
            and checkpoint["stage"] == stage
            and checkpoint["snapshot_sha256"] == expected_hash,
            f"Invalid {stage} checkpoint",
        )
        require(sorted(checkpoint["flags"]) == tracked, f"Missing {stage} revisions")

    current = deepcopy(baseline)
    heads = {
        name: value["uuid"] for name, value in revisions["baseline"]["flags"].items()
    }
    require(
        all(isinstance(head, str) and head for head in heads.values()),
        "Missing baseline revision",
    )
    stage_ops = {"publish": [], "restore": []}
    for operation in journal:
        phase = operation.get("phase")
        require(phase in stage_ops, "Invalid operation phase")
        stage_ops[phase].append(operation)
    require(
        journal == stage_ops["publish"] + stage_ops["restore"],
        "Operations out of phase",
    )
    require(bool(stage_ops["publish"]), "No release operations")

    def replay(phase, target):
        for op in stage_ops[phase]:
            name = op.get("flag")
            require(
                name in selected and op.get("status") == "confirmed",
                "Unconfirmed or unselected write",
            )
            require(
                op.get("before_uuid") == heads[name]
                and isinstance(op.get("after_uuid"), str)
                and op["after_uuid"] != heads[name],
                f"Broken revision chain for {name}",
            )
            current_flag = current["flags"][name]
            require(
                encoded(op.get("before")) == encoded(current_flag),
                f"Operation before state mismatch for {name}",
            )
            expected = deepcopy(current_flag)
            action = op.get("action")
            if action == "remove_dependency":
                dependency = op.get("prerequisite")
                require(
                    dependency in expected["prerequisites"],
                    "Dependency removal was not present",
                )
                expected["prerequisites"].remove(dependency)
            elif action == "add_dependency":
                dependency = op.get("prerequisite")
                require(
                    dependency in tracked
                    and dependency not in expected["prerequisites"],
                    "Invalid dependency addition",
                )
                expected["prerequisites"].append(dependency)
                expected["prerequisites"].sort()
            elif action == "update_flag":
                expected["environment_default"] = deepcopy(
                    target["flags"][name]["environment_default"]
                )
                expected["ordinary_overrides"] = deepcopy(
                    target["flags"][name]["ordinary_overrides"]
                )
            else:
                raise ValueError("Unknown release operation")
            require(
                encoded(op.get("after")) == encoded(expected),
                f"Operation after state mismatch for {name}",
            )
            current["flags"][name] = expected
            heads[name] = op["after_uuid"]
        require(
            encoded(current) == encoded(target),
            f"{phase} did not reach expected snapshot",
        )
        stage = "candidate" if phase == "publish" else "rollback"
        require(
            heads
            == {
                name: value["uuid"] for name, value in revisions[stage]["flags"].items()
            },
            f"{stage} revision heads differ",
        )

    replay("publish", candidate)
    replay("restore", baseline)
    scenario = yaml.safe_load((evidence / "scenario.yml").read_bytes())
    case = report["cases"]["journey"]
    stage_for = {
        "baseline_control": "baseline",
        "baseline": "baseline",
        "candidate_fresh": "candidate",
        "candidate_warm": "candidate",
        "before_rollback": "candidate",
        "rollback": "rollback",
        "rollback_warm": "rollback",
    }
    phase_bounds = {}
    for phase, stage in stage_for.items():
        step = case["steps"][phase]
        expected = report["expected"][
            "candidate" if stage == "candidate" else "baseline"
        ]
        require(sorted(expected) == tracked, f"Missing expectations for {phase}")
        require(
            step["status"] == "PASS" and step["release_stage"] == stage,
            f"Failed phase {phase}",
        )
        require(
            step["revision_uuids"]
            == {name: item["uuid"] for name, item in revisions[stage]["flags"].items()},
            f"Wrong revisions for {phase}",
        )
        require(
            encoded(step["expected_evaluation"]) == encoded(expected),
            f"Wrong evaluation expectation for {phase}",
        )
        windows = (
            ("open", "complete")
            if phase in ("baseline_control", "candidate_fresh", "rollback")
            else ("action",)
        )
        bounds = [step["windows"][name] for name in windows]
        require(
            all(
                isinstance(pair, list) and len(pair) == 2 and 0 <= pair[0] < pair[1]
                for pair in bounds
            ),
            f"Invalid observation windows for {phase}",
        )
        phase_bounds[phase] = (bounds[0][0], bounds[-1][1])
        if len(bounds) == 2:
            require(
                bounds[0][1] <= bounds[1][0],
                f"Overlapping observation windows for {phase}",
            )
        for start, end in bounds:
            matching = []
            for event in step["observations"]:
                if not start <= event.get("sequence", -1) < end:
                    continue
                if event.get("identity") != case["identity"]:
                    continue
                traits = event.get("traits", {})
                if any(
                    key not in traits or encoded(traits[key]) != encoded(value)
                    for key, value in case["traits"].items()
                ):
                    continue
                actual = event.get("flags", {})
                correct = (
                    event.get("http_status") == 200
                    and not event.get("parse_error")
                    and all(
                        name in actual
                        and all(
                            key in actual[name]
                            and encoded(actual[name][key]) == encoded(value[key])
                            for key in ("enabled", "value")
                        )
                        for name, value in expected.items()
                    )
                )
                require(correct, f"Unexpected observed evaluation for {phase}")
                matching.append(event)
            require(matching, f"Missing observed evaluation for {phase}")
        if phase in (
            "baseline_control",
            "candidate_fresh",
            "candidate_warm",
            "rollback",
            "rollback_warm",
        ):
            assertions = scenario["after_change"]
            if "expected_state" in assertions:
                require(
                    encoded(step["persisted_state"]["after"])
                    == encoded(assertions["expected_state"]),
                    f"Persisted state mismatch for {phase}",
                )
            variables = {**step.get("remembered", {}), "identity": case["identity"]}
            # Warm phases retain values from the opening phase.
            opening = "baseline" if phase == "candidate_warm" else "before_rollback"
            if phase in ("candidate_warm", "rollback_warm"):
                variables.update(case["steps"][opening]["remembered"])
            expected_checks = []
            for key, comparison in (
                ("expect", "equals"),
                ("expect_contains", "contains"),
            ):
                for selector, template in assertions.get(key, {}).items():
                    value = render_template(template, variables)
                    expected_checks.append((selector, comparison, value))
            for selector, template in (
                assertions.get("expect_by_phase", {}).get(phase, {}).items()
            ):
                expected_checks.append(
                    (selector, "equals", render_template(template, variables))
                )
            checks = step.get("checks", [])
            require(
                len(checks) == len(expected_checks),
                f"Missing journey checks for {phase}",
            )
            for check, (selector, comparison, value) in zip(
                checks, expected_checks, strict=True
            ):
                actual = check.get("actual")
                require(
                    check.get("selector") == selector
                    and check.get("comparison") == comparison
                    and check.get("expected") == value
                    and check.get("passed") is True
                    and isinstance(actual, str)
                    and (
                        value == actual if comparison == "equals" else value in actual
                    ),
                    f"Journey check mismatch for {phase}",
                )
    transitions = report["transition_windows"]
    publish = transitions["publish"]
    restore = transitions["restore"]
    order = (
        phase_bounds["baseline_control"],
        phase_bounds["baseline"],
        (publish["start"], publish["end"]),
        phase_bounds["candidate_fresh"],
        phase_bounds["candidate_warm"],
        phase_bounds["before_rollback"],
        (restore["start"], restore["end"]),
        phase_bounds["rollback"],
        phase_bounds["rollback_warm"],
    )
    require(
        all(
            left[0] <= left[1] and left[1] <= right[0]
            for left, right in pairwise(order)
        ),
        "Release phases or transition windows overlap",
    )
    for phase, window in transitions.items():
        for event in report["transition_observations"][phase]:
            require(
                window["start"] <= event["sequence"] < window["end"],
                f"Event outside {phase} transition window",
            )
    return report["candidate_sha256"]


def main():
    try:
        digest = verify_evidence(sys.argv[1])
    except (OSError, KeyError, IndexError, TypeError, ValueError) as error:
        print(f"Evidence verification failed: {error}", file=sys.stderr)
        return 1
    print(f"Dry-run promotion accepted candidate {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
