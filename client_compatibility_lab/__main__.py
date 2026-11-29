import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from zipfile import BadZipFile

import httpx
import yaml
from flagsmith import Flagsmith
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import Error as BrowserError

from .existing import run_existing
from .existing_flagsmith import authenticate, inspect_project
from .external import run_external
from .flagsmith_lab import FlagsmithLab, LabError
from .gateway import create_app, load_builds
from .models import Candidate, Manifest, RehearsalManifest, digest, read_input
from .rehearsal import run_rehearsal
from .rehearsal_browser import money
from .runner import run_cases


def smoke_test(args, manifest, builds, candidate, report) -> str:
    identifiers = set()
    for case in manifest.cases:
        if case.id in identifiers:
            raise LabError(f"Duplicate case ID: {case.id}")
        identifiers.add(case.id)
        if case.build not in manifest.builds or case.check not in manifest.checks:
            raise LabError(f"{case.id} refers to an unknown build or check")

    with FlagsmithLab(args.flagsmith_url, args.state_dir) as flagsmith:
        flagsmith.connect()
        environment = flagsmith.seed(args.candidate.stem, candidate)
    report.update(
        environment=environment["name"],
        flagsmith_dashboard=environment["dashboard"],
    )
    sdk = Flagsmith(
        environment_key=environment["key"],
        api_url=f"{args.flagsmith_url.rstrip('/')}/api/v1/",
        request_timeout_seconds=5,
    )
    app = create_app(sdk, candidate.flag, manifest, builds)
    report["cases"] = asyncio.run(run_cases(app, manifest, args.out))
    statuses = {result["status"] for result in report["cases"]}
    return "ERROR" if "ERROR" in statuses else "FAIL" if "FAIL" in statuses else "PASS"


def run(args) -> int:
    output = args.out
    output.mkdir(parents=True, exist_ok=False)
    rehearsal = args.command == "rehearse"
    report = {"candidate": args.candidate.stem, "cases": [], "status": "ERROR"}
    try:
        manifest, manifest_bytes = read_input(
            args.clients, RehearsalManifest if rehearsal else Manifest
        )
        candidate, candidate_bytes = read_input(args.candidate, Candidate)
        report.update(
            flag=candidate.flag,
            candidate_sha256=digest(candidate_bytes),
            manifest_sha256=digest(manifest_bytes),
        )
        (output / "candidate.yml").write_bytes(candidate_bytes)
        (output / "clients.yml").write_bytes(manifest_bytes)
        builds = load_builds(manifest, args.clients.parent)
        if rehearsal:
            baseline, baseline_bytes = read_input(args.baseline, Candidate)
            report["baseline_sha256"] = digest(baseline_bytes)
            (output / "baseline.yml").write_bytes(baseline_bytes)
            with FlagsmithLab(args.flagsmith_url, args.state_dir) as flagsmith:
                flagsmith.connect()
                report["status"] = run_rehearsal(
                    flagsmith,
                    manifest,
                    builds,
                    baseline,
                    candidate,
                    args.candidate.stem,
                    output,
                    report,
                )
        else:
            report["status"] = smoke_test(args, manifest, builds, candidate, report)
    except (
        BadZipFile,
        BrowserError,
        httpx.HTTPError,
        LabError,
        OSError,
        TimeoutError,
        ValueError,
        yaml.YAMLError,
    ) as error:
        report["error"] = str(error)
        print(f"ERROR {error}", file=sys.stderr)

    (output / "report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    templates = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=select_autoescape(["html"]),
    )
    templates.filters["money"] = money
    template = "rehearsal_report.html" if rehearsal else "report.html"
    page = templates.get_template(template).render(report=report)
    (output / "index.html").write_text(page, encoding="utf-8")
    print(f"{report['status']} {output / 'index.html'}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check shipped builds against a Flagsmith candidate"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    smoke = commands.add_parser("run", help="Seed Flagsmith and run the browser checks")
    rehearsal = commands.add_parser(
        "rehearse", help="Publish, replay, and restore a Flagsmith rollout"
    )
    external = commands.add_parser(
        "journey", help="Run a custom browser journey across a Flagsmith change"
    )
    external.add_argument(
        "--baseline", type=Path, default=Path("demo/releases/baseline.yml")
    )
    external.add_argument("--journey", type=Path, required=True)
    external.add_argument("--app-command", required=True)
    external.add_argument("--app-url", required=True)
    external.add_argument(
        "--version", required=True, help="App version used for canary selection"
    )
    existing = commands.add_parser(
        "run-existing",
        help="Rehearse an existing Flagsmith flag with an observed app and YAML journey",
    )
    inspect = commands.add_parser(
        "inspect", help="List environments and flags in a Flagsmith project"
    )
    inspect.add_argument("--project-id", type=int, required=True)
    inspect.add_argument(
        "--flagsmith-url",
        default=f"http://127.0.0.1:{os.environ.get('LAB_FLAGSMITH_PORT', '8015')}",
    )
    inspect.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    existing.add_argument(
        "--source-env", required=True, help="Source environment SDK key"
    )
    existing.add_argument(
        "--candidate-env", required=True, help="Candidate environment SDK key"
    )
    existing.add_argument(
        "--flag",
        action="append",
        required=True,
        help="Existing flag name, repeat for a release",
    )
    existing.add_argument("--scenario", type=Path, required=True, help="YAML journey")
    existing.add_argument(
        "--read-state-command",
        help="Trusted read-only command printing JSON around the first journey click",
    )
    existing.add_argument(
        "--storage-state",
        type=Path,
        help="Playwright storage state for the test user's session",
    )
    existing.add_argument(
        "--sdk-key-type",
        choices=("server", "client"),
        default="server",
        help="Use a client key for apps that expose their SDK settings to the browser",
    )
    existing.add_argument(
        "--app-command", required=True, help="Command to start the test app"
    )
    existing.add_argument("--app-url", required=True, help="Local URL of the test app")
    existing.add_argument(
        "--out", type=Path, required=True, help="New evidence directory"
    )
    existing.add_argument(
        "--flagsmith-url",
        default=f"http://127.0.0.1:{os.environ.get('LAB_FLAGSMITH_PORT', '8015')}",
    )
    existing.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    smoke.add_argument("--clients", type=Path, default=Path("demo/clients.yml"))
    rehearsal.add_argument("--clients", type=Path, default=Path("demo/rehearsal.yml"))
    rehearsal.add_argument(
        "--baseline", type=Path, default=Path("demo/releases/baseline.yml")
    )
    port = os.environ.get("LAB_FLAGSMITH_PORT", "8015")
    for command in (smoke, rehearsal, external):
        command.add_argument("--candidate", type=Path, required=True)
        command.add_argument(
            "--out", type=Path, required=True, help="New evidence directory"
        )
        command.add_argument("--flagsmith-url", default=f"http://127.0.0.1:{port}")
        command.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
                authenticate(lab, os.environ.get("FLAGGUARD_MANAGEMENT_API_KEY"))
                print(json.dumps(inspect_project(lab, args.project_id), indent=2))
            return 0
        if args.command == "run-existing":
            return run_existing(args)
        return run_external(args) if args.command == "journey" else run(args)
    except (OSError, LabError, httpx.HTTPError, ValueError) as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
