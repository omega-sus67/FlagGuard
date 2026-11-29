"""Rehearse an existing Flagsmith flag with observed remote SDK evaluations."""

import asyncio
import json
import os
import shlex
import signal
import subprocess
from contextlib import AsyncExitStack
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from flagsmith import Flagsmith
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from .existing_flagsmith import authenticate
from .external import make_session, same_document, wait_for_app
from .flagsmith_lab import FlagsmithLab, LabError, json_bytes
from .models import digest, read_input
from .observer import EvaluationObserver
from .rehearsal import EnvironmentDocument
from .release import flag_changes, prepare_release, project_document
from .runner import serve
from .scenario import Scenario, prepare, verify


def read_app_state(command, path):
    env = {**os.environ, "FLAGGUARD_JOURNEY_PATH": path}
    env.pop("FLAGGUARD_MANAGEMENT_API_KEY", None)
    completed = subprocess.run(
        shlex.split(command), check=True, capture_output=True, timeout=15, env=env
    )
    return json.loads(completed.stdout)


def evaluated(sdk, flag, identity, traits):
    value = sdk.get_identity_flags(identity, traits, transient=True).get_flag(flag)
    return {"name": flag, "enabled": value.enabled, "value": value.value}


def select_identity(lab, env, candidate, flag, scenario):
    source_doc = lab.request("GET", env.environment_path + "document/")
    candidate_doc = lab.request("GET", candidate.environment_path + "document/")
    # Percentage splits can hash the environment key. Construct the candidate
    # document for the cloned environment while preserving its other flags.
    projected = deepcopy(source_doc)
    feature_id = env.feature_id
    belongs = lambda item: item["feature"]["id"] == feature_id
    projected["feature_states"] = [
        item for item in projected["feature_states"] if not belongs(item)
    ] + [item for item in candidate_doc["feature_states"] if belongs(item)]
    candidate_segments = {
        item["id"]: item for item in candidate_doc["project"]["segments"]
    }
    for segment in projected["project"]["segments"]:
        other = candidate_segments.get(segment["id"], {})
        segment["feature_states"] = [
            item for item in segment["feature_states"] if not belongs(item)
        ] + [item for item in other.get("feature_states", []) if belongs(item)]
    source_sdk = Flagsmith(
        offline_mode=True, offline_handler=EnvironmentDocument(source_doc)
    )
    candidate_sdk = Flagsmith(
        offline_mode=True, offline_handler=EnvironmentDocument(projected)
    )
    candidates = (
        [scenario.identity]
        if scenario.identity is not None
        else (f"flagguard-witness-{i:04d}" for i in range(1, 1025))
    )
    for identity in candidates:
        baseline = evaluated(source_sdk, flag, identity, scenario.traits)
        desired = evaluated(candidate_sdk, flag, identity, scenario.traits)
        if json_bytes(baseline) != json_bytes(desired):
            return identity, baseline, desired
    raise LabError(
        "Could not find an identity affected by the selected flag change. "
        "Choose traits and an identity that match the intended targeting rule."
    )


def evaluated_release(sdk, names, identity, traits):
    flags = sdk.get_identity_flags(identity, traits, transient=True)
    result = {}
    for name in names:
        value = flags.get_flag(name)
        if value is None:
            raise LabError(f"Flagsmith evaluation did not include {name!r}")
        result[name] = {"enabled": value.enabled, "value": value.value}
    return result


def select_release_identity(lab, release, scenario):
    source = lab.request("GET", release.env.environment_path + "document/")
    desired = lab.request("GET", release.candidate.environment_path + "document/")
    selected_ids = {release.index[name] for name in release.selected}
    projected = project_document(source, desired, selected_ids)
    baseline_sdk = Flagsmith(
        offline_mode=True, offline_handler=EnvironmentDocument(source)
    )
    candidate_sdk = Flagsmith(
        offline_mode=True, offline_handler=EnvironmentDocument(projected)
    )
    identities = (
        [scenario.identity]
        if scenario.identity is not None
        else (f"flagguard-witness-{i:04d}" for i in range(1, 1025))
    )
    for identity in identities:
        baseline = evaluated_release(
            baseline_sdk, release.tracked, identity, scenario.traits
        )
        candidate = evaluated_release(
            candidate_sdk, release.tracked, identity, scenario.traits
        )
        if json_bytes(baseline) != json_bytes(candidate):
            return identity, baseline, candidate
    raise LabError(
        "Could not find an identity affected by the selected release. "
        "Choose traits and an identity matching the intended targeting rules."
    )


def segment_snapshot(lab, project_id, *states):
    segment_ids = {
        entry["segment"]["id"]
        for snapshot in states
        for entry in snapshot["segment_overrides"]
    }
    return {
        str(segment_id): lab.request(
            "GET", f"/api/v1/projects/{project_id}/segments/{segment_id}/"
        )
        for segment_id in sorted(segment_ids)
    }


def check_segments(lab, project_id, expected, *states):
    if segment_snapshot(lab, project_id, *states) != expected:
        raise LabError("A targeting segment changed during the rehearsal")


async def take_step(
    report,
    phase,
    revision,
    page,
    observer,
    identity,
    traits,
    expected,
    output,
    trace,
    action,
):
    result = {
        "status": "ERROR",
        "revision_uuids": {
            name: value["uuid"] for name, value in revision["flags"].items()
        },
        "release_stage": revision["stage"],
        "trace": trace,
        "expected_evaluation": expected,
    }
    if len(revision["flags"]) == 1:
        result["revision_uuid"] = next(iter(revision["flags"].values()))["uuid"]
    report["cases"]["journey"]["steps"][phase] = result
    start = len(observer.events)
    value = None
    try:
        value = await action(result)
        observer.require_evaluation(start, identity, traits, expected)
        result["status"] = "PASS"
    except AssertionError as error:
        result.update(status="FAIL", error=str(error) or "Journey assertion failed")
        try:
            observer.require_evaluation(start, identity, traits, expected)
        except LabError as observation_error:
            result.update(
                status="ERROR", error=f"{result['error']}; {observation_error}"
            )
    except Exception as error:  # noqa: BLE001 - external app and browser may fail
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        result.setdefault("windows", {"action": [start, len(observer.events)]})
        result["observations"] = deepcopy(observer.events[start:])
        filename = f"{phase}.png"
        try:
            await page.screenshot(path=output / filename, timeout=5000)
            result["screenshot"] = filename
        except Exception as error:  # noqa: BLE001 - evidence collection
            result.update(status="ERROR", error=f"Screenshot failed: {error}")
        print(f"{result['status']:5} {phase}", flush=True)
    return value if result["status"] == "PASS" else None


async def rehearsal(
    browser,
    args,
    lab,
    release,
    sdk_key,
    identity,
    scenario,
    observer,
    report,
):
    async with AsyncExitStack() as stack:
        sdk = Flagsmith(
            environment_key=sdk_key,
            api_url=lab.base_url + "/api/v1/",
            request_timeout_seconds=5,
        )
        baseline_state = release.baseline
        candidate_state = release.desired
        baseline_revision = report["revisions"]["baseline"]
        baseline_flag = await asyncio.to_thread(
            evaluated_release, sdk, release.tracked, identity, scenario.traits
        )
        if json_bytes(baseline_flag) != json_bytes(report["expected"]["baseline"]):
            raise LabError("The cloned baseline evaluates differently from the source")

        async def new_session(name):
            page = await make_session(
                stack,
                browser,
                args.out,
                "journey",
                name,
                storage_state=args.storage_state,
            )
            page.set_default_timeout(scenario.timeout_ms)
            return page

        async def open_journey(page, result, journey=scenario):
            values = await prepare(page, args.app_url, identity, journey)
            result["remembered"] = values
            return values

        async def complete_journey(page, values, result, journey=scenario, *, phase):
            async def record_state(moment):
                state = result.setdefault("persisted_state", {})
                state[moment] = await asyncio.to_thread(
                    read_app_state, args.read_state_command, journey.open
                )

            checks = await verify(
                page,
                values,
                journey,
                record_state if args.read_state_command else None,
                phase=phase,
            )
            result["checks"] = checks
            if "expected_state" in journey.after_change.model_fields_set:
                actual = result["persisted_state"]["after"]
                expected = journey.after_change.expected_state
                if json_bytes(actual) != json_bytes(expected):
                    raise AssertionError(
                        f"Persisted state after first click: expected {expected!r}, got {actual!r}"
                    )
            failed = [check for check in checks if not check["passed"]]
            if failed:
                check = failed[0]
                raise AssertionError(
                    f"{check['selector']}: expected {check['expected']!r}, got {check['actual']!r}"
                )
            return values

        async def fresh_journey(page, result, journey=scenario, *, phase):
            # Observe both the initial fetch and completion. A cached default must
            # not turn a missing evaluation into a passing rehearsal.
            start = len(observer.events)
            values = await open_journey(page, result, journey)
            result.setdefault("windows", {})["open"] = [start, len(observer.events)]
            observer.require_evaluation(start, identity, scenario.traits, expected_flag)
            start = len(observer.events)
            try:
                await complete_journey(page, values, result, journey, phase=phase)
            except AssertionError:
                # Attribute a failed completion only when that action also evaluated the flag.
                result["windows"]["complete"] = [start, len(observer.events)]
                observer.require_evaluation(
                    start, identity, scenario.traits, expected_flag
                )
                raise
            result["windows"]["complete"] = [start, len(observer.events)]
            observer.require_evaluation(start, identity, scenario.traits, expected_flag)
            return values

        expected_flag = baseline_flag
        control = await new_session("baseline-control")
        control_scenario = scenario.model_copy(
            update={"open": scenario.baseline_open or scenario.open}
        )
        await take_step(
            report,
            "baseline_control",
            baseline_revision,
            control,
            observer,
            identity,
            scenario.traits,
            baseline_flag,
            args.out,
            "journey-baseline-control.zip",
            lambda result: fresh_journey(
                control, result, control_scenario, phase="baseline_control"
            ),
        )
        if report["cases"]["journey"]["steps"]["baseline_control"]["status"] != "PASS":
            report["recovery"]["trigger"] = (
                "The complete baseline journey blocked publication"
            )
            return

        warm = await new_session("warm")
        values = await take_step(
            report,
            "baseline",
            baseline_revision,
            warm,
            observer,
            identity,
            scenario.traits,
            baseline_flag,
            args.out,
            "journey-warm.zip",
            lambda result: open_journey(warm, result),
        )
        await asyncio.to_thread(release.verify)
        if report["cases"]["journey"]["steps"]["baseline"]["status"] != "PASS":
            report["recovery"]["trigger"] = "Baseline checks blocked publication"
            return

        token = uuid4().hex
        await warm.evaluate(
            "(token) => { globalThis.__flagguard_document = token; }", token
        )
        candidate_tab = None
        candidate_values = None
        try:
            await asyncio.to_thread(release.verify_inputs)
            publish_start = len(observer.events)
            try:
                await asyncio.to_thread(release.apply, candidate_state, "publish")
            finally:
                report.setdefault("transition_windows", {})["publish"] = {
                    "start": publish_start,
                    "end": len(observer.events),
                }
            revision = await asyncio.to_thread(release.checkpoint, candidate_state)
            revision["stage"] = "candidate"
            report["revisions"]["candidate"] = revision
            expected_flag = await asyncio.to_thread(
                evaluated_release, sdk, release.tracked, identity, scenario.traits
            )
            if json_bytes(expected_flag) != json_bytes(report["expected"]["candidate"]):
                raise LabError(
                    "The cloned candidate evaluates differently from the candidate environment"
                )

            fresh = await new_session("fresh")
            await take_step(
                report,
                "candidate_fresh",
                revision,
                fresh,
                observer,
                identity,
                scenario.traits,
                expected_flag,
                args.out,
                "journey-fresh.zip",
                lambda result: fresh_journey(fresh, result, phase="candidate_fresh"),
            )

            async def warm_action(result):
                await same_document(warm, token)
                response = await complete_journey(
                    warm, values, result, phase="candidate_warm"
                )
                await same_document(warm, token)
                return response

            await take_step(
                report,
                "candidate_warm",
                revision,
                warm,
                observer,
                identity,
                scenario.traits,
                expected_flag,
                args.out,
                "journey-warm.zip",
                warm_action,
            )
            candidate_tab = await new_session("candidate-tab")
            candidate_values = await take_step(
                report,
                "before_rollback",
                revision,
                candidate_tab,
                observer,
                identity,
                scenario.traits,
                expected_flag,
                args.out,
                "journey-candidate-tab.zip",
                lambda result: open_journey(candidate_tab, result),
            )
            candidate_token = uuid4().hex
            await candidate_tab.evaluate(
                "(token) => { globalThis.__flagguard_document = token; }",
                candidate_token,
            )
            await asyncio.to_thread(release.verify)
        finally:
            try:
                if release.uncertain:
                    report["recovery"]["status"] = "ERROR"
                    report["recovery"]["error"] = (
                        "A write outcome is ambiguous; the clone was left for inspection"
                    )
                elif release.changed:
                    report["recovery"]["status"] = "ERROR"
                    try:
                        restore_start = len(observer.events)
                        try:
                            await asyncio.to_thread(
                                release.apply, baseline_state, "restore"
                            )
                        finally:
                            report.setdefault("transition_windows", {})["restore"] = {
                                "start": restore_start,
                                "end": len(observer.events),
                            }
                        rollback = await asyncio.to_thread(
                            release.checkpoint, baseline_state
                        )
                        rollback["stage"] = "rollback"
                        report["revisions"]["rollback"] = rollback
                        report["recovery"]["status"] = "RESTORED"
                        report["recovery"]["management_verified"] = True
                    except Exception as error:
                        report["recovery"]["error"] = f"{type(error).__name__}: {error}"
                        raise
            finally:
                report["operations"] = deepcopy(release.journal)
                report["transition_observations"] = {
                    phase: deepcopy(observer.events[window["start"] : window["end"]])
                    for phase, window in report.get("transition_windows", {}).items()
                }

        rollback = report["revisions"]["rollback"]
        expected_flag = await asyncio.to_thread(
            evaluated_release, sdk, release.tracked, identity, scenario.traits
        )
        if json_bytes(expected_flag) != json_bytes(baseline_flag):
            raise LabError("The restored flag does not evaluate to the baseline")

        fresh = await new_session("rollback")
        await take_step(
            report,
            "rollback",
            rollback,
            fresh,
            observer,
            identity,
            scenario.traits,
            expected_flag,
            args.out,
            "journey-rollback.zip",
            lambda result: fresh_journey(fresh, result, phase="rollback"),
        )
        if candidate_values is not None:

            async def rollback_action(result):
                await same_document(candidate_tab, candidate_token)
                response = await complete_journey(
                    candidate_tab, candidate_values, result, phase="rollback_warm"
                )
                await same_document(candidate_tab, candidate_token)
                return response

            await take_step(
                report,
                "rollback_warm",
                rollback,
                candidate_tab,
                observer,
                identity,
                scenario.traits,
                expected_flag,
                args.out,
                "journey-candidate-tab.zip",
                rollback_action,
            )
        else:
            report["cases"]["journey"]["steps"]["rollback_warm"] = {
                "status": "ERROR",
                "revision_uuids": {
                    name: value["uuid"] for name, value in rollback["flags"].items()
                },
                "release_stage": "rollback",
                "error": "Candidate journey did not open successfully",
            }
        await asyncio.to_thread(release.verify)
        report["recovery"]["status"] = (
            "VERIFIED"
            if all(
                report["cases"]["journey"]["steps"][name]["status"] == "PASS"
                for name in ("rollback", "rollback_warm")
            )
            else "VERIFICATION_FAILED"
        )


async def execute(lab, args, scenario, report):
    release = await asyncio.to_thread(
        prepare_release,
        lab,
        args.source_env,
        args.candidate_env,
        args.flag,
        args.out,
        report,
    )
    env = release.env
    baseline_bytes = json_bytes(release.baseline)
    candidate_bytes = json_bytes(release.desired)
    (args.out / "baseline.json").write_bytes(baseline_bytes)
    (args.out / "candidate.json").write_bytes(candidate_bytes)
    report.update(
        baseline_sha256=digest(baseline_bytes),
        candidate_sha256=digest(candidate_bytes),
        change={
            "baseline": release.baseline,
            "candidate": release.desired,
            "differences": flag_changes(release.baseline, release.desired),
        },
    )
    report["revisions"]["baseline"]["stage"] = "baseline"
    identity, baseline, desired = await asyncio.to_thread(
        select_release_identity, lab, release, scenario
    )
    report["expected"] = {"baseline": baseline, "candidate": desired}
    report["cases"] = {
        "journey": {
            "identity": identity,
            "app_version": scenario.traits.get("app_version", "not supplied"),
            "traits": scenario.traits,
            "steps": {},
        }
    }

    sdk_key = env.key
    if args.sdk_key_type == "server":
        sdk_key = lab.request(
            "POST", env.environment_path + "api-keys/", {"name": "FlagGuard rehearsal"}
        )["key"]
    observer = EvaluationObserver(lab.base_url, sdk_key, release.tracked)
    try:
        async with serve(observer.app) as proxy_url:
            command = shlex.split(args.app_command)
            if not command:
                raise LabError("App command is empty")
            variables = {
                **os.environ,
                "FLAGSMITH_ENVIRONMENT_KEY": sdk_key,
                "FLAGSMITH_API_URL": proxy_url + "/api/v1/",
                "FLAGGUARD_IDENTITY": identity,
                "FLAGGUARD_TRAITS": json.dumps(scenario.traits, sort_keys=True),
            }
            variables.pop("FLAGGUARD_APP_VERSION", None)
            if "app_version" in scenario.traits:
                variables["FLAGGUARD_APP_VERSION"] = str(scenario.traits["app_version"])
            # Management credentials are only for the orchestrator.
            variables.pop("FLAGGUARD_MANAGEMENT_API_KEY", None)
            with (args.out / "app.log").open("w") as log:
                process = await asyncio.to_thread(
                    subprocess.Popen,
                    command,
                    env=variables,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    await wait_for_app(args.app_url, process)
                    async with async_playwright() as playwright:
                        browser = await playwright.chromium.launch()
                        try:
                            await rehearsal(
                                browser,
                                args,
                                lab,
                                release,
                                sdk_key,
                                identity,
                                scenario,
                                observer,
                                report,
                            )
                            if process.poll() is not None:
                                raise LabError(
                                    "The app exited during the rehearsal; see app.log"
                                )
                        finally:
                            await browser.close()
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.to_thread(process.wait, 5)
                    except subprocess.TimeoutExpired:
                        pass
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await asyncio.to_thread(process.wait)
    finally:
        await observer.close()


def value_changes(report):
    """Summarize flag defaults without changing the underlying snapshots."""
    change = report.get("change", {})
    baseline = change.get("baseline", {}).get("flags", {})
    candidate = change.get("candidate", {}).get("flags", {})
    summaries = {}
    for name, before in baseline.items():
        if name not in candidate:
            continue
        left = before["environment_default"]
        right = candidate[name]["environment_default"]
        default_changed = json_bytes(left) != json_bytes(right)
        old_overrides = {
            item["segment_id"]: item for item in before["ordinary_overrides"]
        }
        new_overrides = {
            item["segment_id"]: item for item in candidate[name]["ordinary_overrides"]
        }
        overrides = [
            {
                "segment_id": segment_id,
                "before": old_overrides.get(segment_id),
                "after": new_overrides.get(segment_id),
            }
            for segment_id in sorted(old_overrides.keys() | new_overrides.keys())
            if json_bytes(old_overrides.get(segment_id))
            != json_bytes(new_overrides.get(segment_id))
        ]
        if not default_changed and not overrides:
            continue
        summary = {
            "before": left,
            "after": right,
            "default_changed": default_changed,
            "items": [],
            "overrides": overrides,
        }
        values = [item.get("value") for item in (left, right)]
        if default_changed and all(
            isinstance(value, dict) and value.get("type") == "string"
            for value in values
        ):
            try:
                arrays = [json.loads(value["value"]) for value in values]
            except (ValueError, TypeError, KeyError):
                arrays = []
            if len(arrays) == 2 and all(
                isinstance(array, list)
                and all(
                    isinstance(item, dict) and isinstance(item.get("id"), str)
                    for item in array
                )
                and len({item["id"] for item in array}) == len(array)
                for array in arrays
            ):
                old, new = ({item["id"]: item for item in array} for array in arrays)
                for item_id in old.keys() - new.keys():
                    summary["items"].append("Removed: " + item_id)
                for item_id in new.keys() - old.keys():
                    summary["items"].append("Added: " + item_id)
                for item_id in old.keys() & new.keys():
                    if json_bytes(old[item_id]) != json_bytes(new[item_id]):
                        summary["items"].append("Changed: " + item_id)
                if [item["id"] for item in arrays[0] if item["id"] in new] != [
                    item["id"] for item in arrays[1] if item["id"] in old
                ]:
                    summary["items"].append("Order changed")
                summary["items"].sort()
        summaries[name] = summary
    return summaries


def run_existing(args):
    if isinstance(args.flag, str):
        args.flag = [args.flag]
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"status": "ERROR", "mode": "existing", "cases": {}}
    try:
        scenario, content = read_input(args.scenario, Scenario)
        if (
            "expected_state" in scenario.after_change.model_fields_set
            and not args.read_state_command
        ):
            raise LabError("expected_state requires --read-state-command")
        report["scenario_sha256"] = digest(content)
        (args.out / "scenario.yml").write_bytes(content)
        with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
            authenticate(lab, os.environ.get("FLAGGUARD_MANAGEMENT_API_KEY"))
            asyncio.run(execute(lab, args, scenario, report))
        steps = report["cases"]["journey"]["steps"]
        statuses = {step["status"] for step in steps.values()}
        report["status"] = (
            "ERROR" if "ERROR" in statuses else "FAIL" if "FAIL" in statuses else "PASS"
        )
    except Exception as error:  # noqa: BLE001 - external app and config can fail
        report.update(status="ERROR", error=f"{type(error).__name__}: {error}")
    report.pop("_segments", None)
    (args.out / "report.json").write_bytes(json_bytes(report) + b"\n")
    templates = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=select_autoescape(["html"]),
    )
    (args.out / "index.html").write_text(
        templates.get_template("journey_report.html").render(
            report=report, value_changes=value_changes(report)
        ),
        encoding="utf-8",
    )
    if report.get("error"):
        print(f"{report['status']} {report['error']}")
    print(f"{report['status']} {args.out / 'index.html'}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]
