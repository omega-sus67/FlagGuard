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

from .flagsmith_lab import FlagsmithLab, LabError
from .gateway import create_app, load_builds
from .models import Candidate, Manifest, digest, read_input
from .runner import run_cases


def run(args) -> int:
    output = args.out
    output.mkdir(parents=True, exist_ok=False)
    report = {"candidate": args.candidate.stem, "cases": [], "status": "ERROR"}
    try:
        manifest, manifest_bytes = read_input(args.clients, Manifest)
        candidate, candidate_bytes = read_input(args.candidate, Candidate)
        report.update(
            candidate_sha256=digest(candidate_bytes),
            manifest_sha256=digest(manifest_bytes),
        )
        (output / "candidate.yml").write_bytes(candidate_bytes)
        identifiers = set()
        for case in manifest.cases:
            if case.id in identifiers:
                raise LabError(f"Duplicate case ID: {case.id}")
            identifiers.add(case.id)
            if case.build not in manifest.builds or case.check not in manifest.checks:
                raise LabError(f"{case.id} refers to an unknown build or check")

        builds = load_builds(manifest, args.clients.parent)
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
        report["cases"] = asyncio.run(run_cases(app, manifest, output))
        statuses = {result["status"] for result in report["cases"]}
        report["status"] = (
            "ERROR" if "ERROR" in statuses else "FAIL" if "FAIL" in statuses else "PASS"
        )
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
    page = templates.get_template("report.html").render(report=report)
    (output / "index.html").write_text(page, encoding="utf-8")
    print(f"{report['status']} {output / 'index.html'}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[report["status"]]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check shipped builds against a Flagsmith candidate"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser(
        "run", help="Seed Flagsmith and run the browser checks"
    )
    command.add_argument("--clients", type=Path, default=Path("demo/clients.yml"))
    command.add_argument("--candidate", type=Path, required=True)
    command.add_argument(
        "--out", type=Path, required=True, help="New evidence directory"
    )
    port = os.environ.get("LAB_FLAGSMITH_PORT", "8015")
    command.add_argument("--flagsmith-url", default=f"http://127.0.0.1:{port}")
    command.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    args = parser.parse_args()
    try:
        return run(args)
    except OSError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
