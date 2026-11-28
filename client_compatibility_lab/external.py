"""Run a user-provided browser journey against an isolated Flagsmith environment."""

import asyncio
import importlib.util
import inspect
import os
import shlex
import subprocess
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import uuid4

import httpx
from flagsmith import Flagsmith
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from .flagsmith_lab import FlagsmithLab, LabError, json_bytes
from .models import Candidate, digest, read_input
from .rehearsal import EnvironmentDocument, Rehearsal, validate_release


def load_journey(path):
    spec = importlib.util.spec_from_file_location("flagguard_journey", path)
    if spec is None or spec.loader is None:
        raise LabError("Could not load the journey file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("prepare", "verify"):
        if not inspect.iscoroutinefunction(getattr(module, name, None)):
            raise LabError(f"Journey must define async {name}()")
    return module


async def invoke(function, *args, phase, cohort):
    parameters = inspect.signature(function).parameters
    options = {}
    if "phase" in parameters:
        options["phase"] = phase
    if "cohort" in parameters:
        options["cohort"] = cohort
    return await function(*args, **options)


async def wait_for_app(url, process):
    async with httpx.AsyncClient(timeout=2, follow_redirects=True) as client:
        for _ in range(120):
            if process.poll() is not None:
                raise LabError(
                    f"App exited with status {process.returncode}; see app.log"
                )
            try:
                if (await client.get(url)).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.25)
    raise LabError(f"App did not become ready at {url}")


def witnesses(document, segment_id, version):
    sdk = Flagsmith(offline_mode=True, offline_handler=EnvironmentDocument(document))
    result = {}
    for i in range(1, 1025):
        identity = f"rehearsal-witness-{i:04d}"
        matches = sdk.get_identity_segments(identity, {"app_version": version})
        cohort = (
            "canary" if any(item.id == segment_id for item in matches) else "holdback"
        )
        result.setdefault(cohort, identity)
        if len(result) == 2:
            return result
    raise LabError("Could not find both canary and holdback for the supplied version")


async def verify_evaluations(
    sdk, baseline, candidate, segment, identities, version, phase
):
    evaluations = {}
    for cohort, identity in identities.items():
        flags = await asyncio.to_thread(
            sdk.get_identity_flags, identity, {"app_version": version}, transient=True
        )
        flag = flags.get_flag(candidate.flag)
        matched = phase == "candidate" and cohort == "canary"
        expected = (
            (candidate.override.payload if matched else candidate.default)
            if phase == "candidate"
            else baseline.default
        )
        reason = (
            f"TARGETING_MATCH; segment={segment['name']}"
            if matched
            else ("DEFAULT" if phase == "candidate" else "STATIC")
        )
        if (
            not flag.enabled
            or flag.value != json_bytes(expected).decode()
            or flag.reason != reason
        ):
            raise LabError(f"Unexpected Flagsmith evaluation for {phase} {cohort}")
        evaluations[cohort] = {
            "identity": identity,
            "app_version": version,
            "reason": flag.reason,
            "payload": expected,
        }
    return evaluations


async def make_session(stack, browser, output, case, phase, *, storage_state=None):
    context = await stack.enter_async_context(
        await browser.new_context(storage_state=storage_state)
    )
    await context.tracing.start(screenshots=True, snapshots=True, sources=True)

    async def stop_trace():
        await context.tracing.stop(path=output / f"{case}-{phase}.zip")

    stack.push_async_callback(stop_trace)
    page = await context.new_page()
    page.set_default_timeout(5000)
    return page


async def run_step(report, case, name, revision, page, action, output, trace):
    step = {"status": "ERROR", "revision_uuid": revision["uuid"], "trace": trace}
    report["cases"][case]["steps"][name] = step
    try:
        value = await action()
        step["status"] = "PASS"
        return value
    except AssertionError as error:
        step.update(status="FAIL", error=str(error) or "Journey assertion failed")
    except Exception as error:  # noqa: BLE001 - user-provided journey code
        step["error"] = f"{type(error).__name__}: {error}"
    finally:
        screenshot = f"{case}-{name}.png"
        try:
            await page.screenshot(path=output / screenshot, timeout=5000)
            step["screenshot"] = screenshot
        except Exception as error:  # noqa: BLE001 - evidence collection
            step.update(status="ERROR", error=f"Screenshot failed: {error}")
        print(f"{step['status']:5} {case} {name}", flush=True)


async def same_document(page, token):
    if await page.evaluate("() => globalThis.__flagguard_document || null") != token:
        raise AssertionError("The original browser document changed during the release")


async def execute(lab, args, baseline, candidate, journey, report):
    validate_release(baseline, candidate)
    env = lab.prepare("External rehearsal", candidate.flag)
    report.update(
        environment=env.name,
        flagsmith_dashboard=env.dashboard,
        revisions={},
        recovery={"status": "NOT_NEEDED"},
        cases={},
    )
    lab.enable_versioning(env)
    segment = lab.create_segment(env, candidate.override)
    report["segment"] = segment
    rehearsal = Rehearsal(
        lab,
        env,
        lab.candidate_state(baseline),
        lab.candidate_state(candidate, segment),
        segment,
        report,
    )
    baseline_revision = await rehearsal.publish("baseline", rehearsal.baseline_state)
    document = lab.request("GET", env.environment_path + "document/")
    identities = witnesses(document, segment["id"], args.version)
    report["cases"] = {
        key: {"identity": value, "app_version": args.version, "steps": {}}
        for key, value in identities.items()
    }
    sdk = Flagsmith(
        environment_key=env.key,
        api_url=lab.base_url + "/api/v1/",
        request_timeout_seconds=5,
    )
    report["evaluations"] = {
        "baseline": await verify_evaluations(
            sdk, baseline, candidate, segment, identities, args.version, "baseline"
        )
    }
    env_vars = {
        **os.environ,
        "FLAGSMITH_ENVIRONMENT_KEY": env.key,
        "FLAGSMITH_API_URL": lab.base_url + "/api/v1/",
        "FLAGGUARD_IDENTITY": identities["canary"],
        "FLAGGUARD_APP_VERSION": args.version,
    }
    command = shlex.split(args.app_command)
    if not command:
        raise LabError("App command is empty")
    with (args.out / "app.log").open("w") as log:
        process = await asyncio.to_thread(
            subprocess.Popen,
            command,
            env=env_vars,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            await wait_for_app(args.app_url, process)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    await replay(
                        browser,
                        journey,
                        args,
                        rehearsal,
                        report,
                        sdk,
                        candidate,
                        segment,
                        identities,
                        baseline_revision,
                        baseline,
                    )
                finally:
                    await browser.close()
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, 5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait)


async def replay(
    browser,
    journey,
    args,
    rehearsal,
    report,
    sdk,
    candidate,
    segment,
    identities,
    baseline_revision,
    baseline,
):
    async with AsyncExitStack() as stack:
        warm = {}
        for cohort, identity in identities.items():
            page = await make_session(stack, browser, args.out, cohort, "warm")
            state = await run_step(
                report,
                cohort,
                "baseline",
                baseline_revision,
                page,
                lambda p=page, i=identity, c=cohort: invoke(
                    journey.prepare, p, args.app_url, i, phase="baseline", cohort=c
                ),
                args.out,
                f"{cohort}-warm.zip",
            )
            token = uuid4().hex
            await page.evaluate(
                "(token) => { globalThis.__flagguard_document = token; }", token
            )
            warm[cohort] = (page, state, token)
        await rehearsal.verify("baseline", rehearsal.baseline_state)
        if any(
            case["steps"]["baseline"]["status"] != "PASS"
            for case in report["cases"].values()
        ):
            report["recovery"]["trigger"] = "Baseline checks blocked publication"
            return

        candidate_tabs = {}
        try:
            revision = await rehearsal.publish("candidate", rehearsal.candidate_state)
            report["evaluations"]["candidate"] = await verify_evaluations(
                sdk, baseline, candidate, segment, identities, args.version, "candidate"
            )
            for cohort, identity in identities.items():
                fresh = await make_session(stack, browser, args.out, cohort, "fresh")

                async def fresh_journey(p=fresh, i=identity, c=cohort):
                    state = await invoke(
                        journey.prepare,
                        p,
                        args.app_url,
                        i,
                        phase="candidate_fresh",
                        cohort=c,
                    )
                    await invoke(
                        journey.verify, p, state, phase="candidate_fresh", cohort=c
                    )

                await run_step(
                    report,
                    cohort,
                    "candidate_fresh",
                    revision,
                    fresh,
                    fresh_journey,
                    args.out,
                    f"{cohort}-fresh.zip",
                )
                page, state, token = warm[cohort]

                async def warm_journey(p=page, s=state, t=token, c=cohort):
                    await same_document(p, t)
                    await invoke(journey.verify, p, s, phase="candidate_warm", cohort=c)
                    await same_document(p, t)

                await run_step(
                    report,
                    cohort,
                    "candidate_warm",
                    revision,
                    page,
                    warm_journey,
                    args.out,
                    f"{cohort}-warm.zip",
                )
                tab = await make_session(
                    stack, browser, args.out, cohort, "candidate-tab"
                )
                state = await run_step(
                    report,
                    cohort,
                    "before_rollback",
                    revision,
                    tab,
                    lambda p=tab, i=identity, c=cohort: invoke(
                        journey.prepare,
                        p,
                        args.app_url,
                        i,
                        phase="before_rollback",
                        cohort=c,
                    ),
                    args.out,
                    f"{cohort}-candidate-tab.zip",
                )
                token = uuid4().hex
                await tab.evaluate(
                    "(token) => { globalThis.__flagguard_document = token; }", token
                )
                candidate_tabs[cohort] = (tab, state, token)
            await rehearsal.verify("candidate", rehearsal.candidate_state)
        finally:
            if "candidate" in report["revisions"]:
                await rehearsal.restore()
            else:
                report["recovery"]["status"] = "UNKNOWN"

        revision = report["revisions"]["rollback"]
        report["evaluations"]["rollback"] = await verify_evaluations(
            sdk, baseline, candidate, segment, identities, args.version, "rollback"
        )
        for cohort, identity in identities.items():
            fresh = await make_session(stack, browser, args.out, cohort, "rollback")

            async def recovered(p=fresh, i=identity, c=cohort):
                state = await invoke(
                    journey.prepare, p, args.app_url, i, phase="rollback", cohort=c
                )
                await invoke(journey.verify, p, state, phase="rollback", cohort=c)

            await run_step(
                report,
                cohort,
                "rollback",
                revision,
                fresh,
                recovered,
                args.out,
                f"{cohort}-rollback.zip",
            )
            page, state, token = candidate_tabs[cohort]

            async def rollback_warm(p=page, s=state, t=token, c=cohort):
                await same_document(p, t)
                await invoke(journey.verify, p, s, phase="rollback_warm", cohort=c)
                await same_document(p, t)

            await run_step(
                report,
                cohort,
                "rollback_warm",
                revision,
                page,
                rollback_warm,
                args.out,
                f"{cohort}-candidate-tab.zip",
            )
        await rehearsal.verify("rollback", rehearsal.baseline_state)
        report["recovery"]["status"] = (
            "VERIFIED"
            if all(
                case["steps"][phase]["status"] == "PASS"
                for case in report["cases"].values()
                for phase in ("rollback", "rollback_warm")
            )
            else "VERIFICATION_FAILED"
        )


def run_external(args):
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"status": "ERROR", "cases": {}}
    try:
        baseline, baseline_bytes = read_input(args.baseline, Candidate)
        candidate, candidate_bytes = read_input(args.candidate, Candidate)
        journey_bytes = args.journey.read_bytes()
        journey = load_journey(args.journey)
        report.update(
            baseline_sha256=digest(baseline_bytes),
            candidate_sha256=digest(candidate_bytes),
            journey_sha256=digest(journey_bytes),
        )
        (args.out / "baseline.yml").write_bytes(baseline_bytes)
        (args.out / "candidate.yml").write_bytes(candidate_bytes)
        (args.out / "journey.py").write_bytes(journey_bytes)
        with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
            lab.connect()
            asyncio.run(execute(lab, args, baseline, candidate, journey, report))
        statuses = {
            step["status"]
            for case in report["cases"].values()
            for step in case["steps"].values()
        }
        report["status"] = (
            "ERROR" if "ERROR" in statuses else "FAIL" if "FAIL" in statuses else "PASS"
        )
    except Exception as error:  # noqa: BLE001 - user-provided journey code
        report.update(status="ERROR", error=f"{type(error).__name__}: {error}")
    (args.out / "report.json").write_bytes(json_bytes(report) + b"\n")
    templates = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=select_autoescape(["html"]),
    )
    (args.out / "index.html").write_text(
        templates.get_template("journey_report.html").render(report=report),
        encoding="utf-8",
    )
    if report.get("error"):
        print(f"{report['status']} {report['error']}")
    print(f"{report['status']} {args.out / 'index.html'}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]
