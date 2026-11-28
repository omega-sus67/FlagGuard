import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx
from flagsmith import Flagsmith
from playwright.async_api import async_playwright

from .checkout import create_checkout
from .flagsmith_lab import FlagEnvironment, FlagsmithLab, LabError
from .rehearsal_browser import checkout_session
from .runner import serve


@dataclass(frozen=True)
class EnvironmentDocument:
    data: dict

    def get_environment(self):
        return self.data


def select_witnesses(sdk, segment, manifest):
    witnesses = {}
    eligible_builds = {case.build for case in manifest.cases if case.cohort == "canary"}
    segment_id = segment["id"]

    def in_segment(identity, version):
        traits = {"app_version": version} if version is not None else {}
        return any(
            item.id == segment_id
            for item in sdk.get_identity_segments(identity, traits)
        )

    for build in sorted(eligible_builds):
        version = manifest.builds[build].version
        for number in range(1, 1025):
            identity = f"rehearsal-witness-{number:04d}"
            cohort = "canary" if in_segment(identity, version) else "holdback"
            witnesses.setdefault((build, cohort), identity)
            if (build, "canary") in witnesses and (build, "holdback") in witnesses:
                break
        else:
            raise LabError(
                f"Could not find both Flagsmith cohorts for client {version}"
            )

    canary = witnesses[(min(eligible_builds), "canary")]
    for case in manifest.cases:
        version = (
            None
            if case.cohort == "missing-version"
            else manifest.builds[case.build].version
        )
        identity = witnesses.get((case.build, case.cohort), canary)
        if in_segment(identity, version) != (case.cohort == "canary"):
            raise LabError(
                f"Flagsmith's environment document disagrees with {case.id}'s cohort"
            )
        yield case, identity


def status_of(steps):
    statuses = {step["status"] for step in steps}
    return "ERROR" if "ERROR" in statuses else "FAIL" if "FAIL" in statuses else "PASS"


def validate_release(baseline, candidate):
    if baseline.flag != candidate.flag or not baseline.enabled or not candidate.enabled:
        raise LabError("Baseline and candidate must enable the same flag")
    if baseline.override is not None:
        raise LabError("Use a baseline with a single default payload")
    if (
        candidate.override is None
        or candidate.override.percentage is None
        or candidate.override.rule.trait != "app_version"
    ):
        raise LabError(
            "The candidate needs a SemVer app_version rule and a percentage split"
        )


@dataclass
class Rehearsal:
    lab: FlagsmithLab
    environment: FlagEnvironment
    baseline_state: dict
    candidate_state: dict
    segment: dict
    report: dict

    async def publish(self, phase, state):
        revisions = self.report["revisions"]
        previous = next(reversed(revisions.values()), {}).get("uuid")
        revision = await asyncio.to_thread(
            self.lab.publish_revision, self.environment, state, previous
        )
        revisions[phase] = revision
        await self.verify(phase, state)
        revision["verified"] = True
        print(f"{phase:9} Flagsmith version {revision['uuid']}", flush=True)
        return revision

    async def verify(self, phase, state):
        await asyncio.to_thread(
            self.lab.verify_revision,
            self.environment,
            state,
            self.report["revisions"][phase],
        )
        await asyncio.to_thread(self.lab.verify_segment, self.environment, self.segment)

    async def restore(self):
        recovery = self.report["recovery"]
        recovery["status"] = "ERROR"
        try:
            await self.verify("candidate", self.candidate_state)
            revision = await self.publish("rollback", self.baseline_state)
        except (LabError, httpx.HTTPError) as error:
            recovery["error"] = str(error)
            raise
        recovery["status"] = "RESTORED"
        return revision


async def replay(rehearsal, app, manifest, baseline, candidate, output):
    report = rehearsal.report
    baseline_revision = await rehearsal.publish("baseline", rehearsal.baseline_state)
    document = await asyncio.to_thread(
        rehearsal.lab.request,
        "GET",
        f"{rehearsal.environment.environment_path}document/",
    )
    offline = Flagsmith(
        offline_mode=True, offline_handler=EnvironmentDocument(document)
    )
    # Select identities before any candidate traffic using Flagsmith's own engine.
    cases = list(select_witnesses(offline, rehearsal.segment, manifest))
    del offline, document

    sessions = []
    assignments = {}
    for case, identity in cases:
        build = manifest.builds[case.build]
        result = {
            "id": case.id,
            "cohort": case.cohort,
            "identity": identity,
            "build_version": build.version,
            "build_sha256": build.sha256,
            "steps": {},
        }
        report["cases"].append(result)
        sessions.append((case, build, identity, result["steps"]))

    async with serve(app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            async with AsyncExitStack() as warm_sessions:
                for case, build, identity, steps in sessions:
                    warm = await warm_sessions.enter_async_context(
                        checkout_session(
                            browser, url, case, build, identity, output, "warm"
                        )
                    )
                    assignments[case.id] = warm
                    async with warm.step("baseline", baseline_revision) as steps[
                        "baseline"
                    ]:
                        await warm.open_quote(
                            steps["baseline"],
                            case.baseline_fee_cents,
                            baseline.default,
                            "STATIC",
                        )
                await rehearsal.verify("baseline", rehearsal.baseline_state)
                baseline_status = status_of(entry[3]["baseline"] for entry in sessions)
                if baseline_status != "PASS":
                    report["recovery"]["trigger"] = (
                        "Baseline checks blocked publication"
                    )
                    return baseline_status

                candidate_tabs = await exercise_candidate(
                    rehearsal,
                    browser,
                    url,
                    sessions,
                    assignments,
                    warm_sessions,
                    candidate,
                    output,
                )
                rollback_revision = report["revisions"]["rollback"]
                for case, build, identity, steps in sessions:
                    async with (
                        checkout_session(
                            browser, url, case, build, identity, output, "rollback"
                        ) as fresh,
                        fresh.step("rollback", rollback_revision) as steps["rollback"],
                    ):
                        await fresh.purchase(
                            steps["rollback"],
                            case.baseline_fee_cents,
                            baseline.default,
                            "STATIC",
                        )
                    if case.id in candidate_tabs:
                        warm = candidate_tabs[case.id]
                        async with warm.step(
                            "rollback-warm", rollback_revision
                        ) as steps["rollback_warm"]:
                            await warm.submit(
                                steps["rollback_warm"],
                                case.candidate_fee_cents,
                                baseline.default,
                                "STATIC",
                            )
                await rehearsal.verify("rollback", rehearsal.baseline_state)
                rollback_checks = (
                    steps[stage]
                    for _, _, _, steps in sessions
                    for stage in ("rollback", "rollback_warm")
                    if stage in steps
                )
                report["recovery"]["status"] = (
                    "VERIFIED"
                    if status_of(rollback_checks) == "PASS"
                    else "VERIFICATION_FAILED"
                )
        finally:
            await browser.close()
    return status_of(step for _, _, _, steps in sessions for step in steps.values())


async def exercise_candidate(
    rehearsal, browser, url, sessions, warm_sessions, stack, candidate, output
):
    report = rehearsal.report
    recovery = report["recovery"]
    recovery["trigger"] = "Candidate rehearsal interrupted"
    candidate_tabs = {}
    try:
        candidate_revision = await rehearsal.publish(
            "candidate", rehearsal.candidate_state
        )
        for case, build, identity, steps in sessions:
            canary = case.cohort == "canary"
            payload = candidate.override.payload if canary else candidate.default
            reason = (
                f"TARGETING_MATCH; segment={rehearsal.segment['name']}"
                if canary
                else "DEFAULT"
            )
            async with (
                checkout_session(
                    browser, url, case, build, identity, output, "fresh"
                ) as fresh,
                fresh.step("candidate-fresh", candidate_revision) as steps[
                    "candidate_fresh"
                ],
            ):
                await fresh.purchase(
                    steps["candidate_fresh"], case.candidate_fee_cents, payload, reason
                )
            warm = warm_sessions[case.id]
            async with warm.step("candidate-warm", candidate_revision) as steps[
                "candidate_warm"
            ]:
                await warm.submit(
                    steps["candidate_warm"], case.baseline_fee_cents, payload, reason
                )
            if canary:
                tab = await stack.enter_async_context(
                    checkout_session(
                        browser, url, case, build, identity, output, "candidate-tab"
                    )
                )
                candidate_tabs[case.id] = tab
                async with tab.step("before-rollback", candidate_revision) as steps[
                    "before_rollback"
                ]:
                    await tab.open_quote(
                        steps["before_rollback"],
                        case.candidate_fee_cents,
                        payload,
                        reason,
                    )
        await rehearsal.verify("candidate", rehearsal.candidate_state)
        candidate_status = status_of(
            steps[stage]
            for _, _, _, steps in sessions
            for stage in ("candidate_fresh", "candidate_warm", "before_rollback")
            if stage in steps
        )
        recovery["trigger"] = {
            "FAIL": "Candidate violated a checkout contract",
            "ERROR": "Candidate evidence was incomplete",
            "PASS": "Candidate passed. Restore the dedicated sandbox",
        }[candidate_status]
    finally:
        if "candidate" in report["revisions"]:
            await rehearsal.restore()
        elif recovery["trigger"] == "Candidate rehearsal interrupted":
            recovery["status"] = "UNKNOWN"
    return candidate_tabs


def run_rehearsal(lab, manifest, builds, baseline, candidate, label, output, report):
    validate_release(baseline, candidate)
    environment = lab.prepare(f"Rehearsal {label}", candidate.flag)
    report.update(
        environment=environment.name,
        flagsmith_dashboard=environment.dashboard,
        flagsmith_feature_id=environment.feature_id,
        flagsmith_versions_path=environment.versions_path,
        revisions={},
        recovery={"status": "NOT_NEEDED"},
    )
    lab.enable_versioning(environment)
    segment = lab.create_segment(environment, candidate.override)
    report["segment"] = segment
    sdk = Flagsmith(
        environment_key=environment.key,
        api_url=f"{lab.base_url}/api/v1/",
        request_timeout_seconds=5,
    )
    app = create_checkout(sdk, candidate.flag, manifest, builds)
    rehearsal = Rehearsal(
        lab,
        environment,
        lab.candidate_state(baseline),
        lab.candidate_state(candidate, segment),
        segment,
        report,
    )
    return asyncio.run(replay(rehearsal, app, manifest, baseline, candidate, output))
