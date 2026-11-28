"""Rehearse two configuration releases against EddieHub's HealthCheck."""

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from client_compatibility_lab.flagsmith_lab import FlagsmithLab, LabError

HERE = Path(__file__).resolve().parent
UPSTREAM = "https://github.com/EddieHubCommunity/HealthCheck.git"
REF = "c92d0141ff1290dfaa326099281ef6bebbd9e736"
FLAG = "optionalchecks"
PREFERENCE = ["defaultBranch"]


@contextmanager
def database():
    name = f"flagguard-healthcheck-{uuid4().hex[:8]}"
    password = token_urlsafe(18)
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-d",
            "--name",
            name,
            "-e",
            f"POSTGRES_PASSWORD={password}",
            "-e",
            "POSTGRES_DB=healthcheck",
            "-p",
            "127.0.0.1::5432",
            "postgres:16",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    try:
        address = subprocess.check_output(
            ["docker", "port", name, "5432/tcp"], text=True
        ).strip()
        deadline = monotonic() + 45
        while monotonic() < deadline:
            ready = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "postgres",
                    "-d",
                    "healthcheck",
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if ready.returncode == 0:
                break
            sleep(0.5)
        else:
            raise LabError("HealthCheck PostgreSQL did not become ready")
        yield f"postgresql://postgres:{password}@{address}/healthcheck"
    finally:
        subprocess.run(["docker", "stop", name], check=False, stdout=subprocess.DEVNULL)


def prepare_checkout(checkout):
    checkout.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    subprocess.run(
        ["git", "fetch", "-q", "--depth=1", UPSTREAM, REF], cwd=checkout, check=True
    )
    subprocess.run(
        ["git", "checkout", "-q", "--detach", "FETCH_HEAD"], cwd=checkout, check=True
    )
    patch_file = checkout / "src/config/flagsmith.js"
    content = patch_file.read_text(encoding="utf-8")
    original = "    environmentID: process.env.NEXT_PUBLIC_FLAGSMITH_ENVIRONMENT_ID,\n"
    if content.count(original) != 1:
        raise LabError("Could not locate the pinned HealthCheck SDK configuration")
    patch_file.write_text(
        content.replace(
            original,
            original
            + "    ...(process.env.FLAGSMITH_API_URL && { api: process.env.FLAGSMITH_API_URL }),\n",
        ),
        encoding="utf-8",
    )
    shutil.copyfile(HERE / "fixture.cjs", checkout / "flagguard-fixture.cjs")
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=checkout, check=True)


def seed_flags(lab, checkout, candidates):
    definitions = json.loads((checkout / "src/config/flagsmith.json").read_bytes())
    relevant = {"tagline", "news", "banner", "repolimit", "platform_stats", FLAG}
    environments = {}
    for release in ("baseline", *candidates):
        environment = lab.prepare(f"HealthCheck {release}", FLAG)
        environments[release] = environment
        for flag in definitions:
            name = flag["name"]
            if name not in relevant:
                continue
            value = flag["value"]
            if name == FLAG and release != "baseline":
                checks = json.loads(flag["initial_value"])
                if release == "unsafe":
                    checks = [item for item in checks if item["id"] != PREFERENCE[0]]
                value = json.dumps(checks, separators=(",", ":"))
            feature = lab.find_or_create(
                f"/api/v1/projects/{environment.project_id}/features/",
                name,
                type="STANDARD",
            )
            state = {
                "environment_default": {
                    "enabled": flag["enabled"],
                    "value": None
                    if value is None
                    else {
                        "type": "integer" if flag["type"] == "int" else "string",
                        "value": str(value),
                    },
                },
                "segment_overrides": [],
            }
            lab.write_state(replace(environment, feature_id=feature["id"]), state)
    return environments


def test_session(path, token):
    state = {
        "cookies": [
            {
                "name": "next-auth.session-token",
                "value": token,
                "domain": "127.0.0.1",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            }
        ],
        "origins": [],
    }
    path.write_text(json.dumps(state), encoding="utf-8")


def rehearse(args, checkout, db_url, environments, candidates):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])
    token = token_urlsafe(32)
    env = {
        **os.environ,
        "DATABASE_URL": db_url,
        "NEXTAUTH_URL": f"http://localhost:{port}",
        "NEXTAUTH_SECRET": token_urlsafe(32),
        "GITHUB_ID": "local-fixture",
        "GITHUB_SECRET": "local-fixture",
        "NEXT_TELEMETRY_DISABLED": "1",
        "HEALTHCHECK_SESSION_TOKEN": token,
    }
    subprocess.run(
        ["node_modules/.bin/prisma", "migrate", "deploy"],
        cwd=checkout,
        env=env,
        check=True,
    )
    storage_state = checkout.parent / "session.json"
    test_session(storage_state, token)

    def fixture(action):
        completed = subprocess.run(
            ["node", "flagguard-fixture.cjs", action],
            cwd=checkout,
            env=env,
            check=True,
            capture_output=action == "read",
            text=True,
        )
        if action == "read":
            return json.loads(completed.stdout)
        return None

    fixture("seed")
    env.pop("HEALTHCHECK_SESSION_TOKEN")
    start = shlex.join([sys.executable, str(HERE / "start.py"), str(checkout), port])
    results = {}
    for release in candidates:
        print(f"\nHealthCheck {release} candidate", flush=True)
        fixture("reset")
        before = fixture("read")
        output = args.out / release
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "client_compatibility_lab",
                "run-existing",
                "--source-env",
                environments["baseline"].key,
                "--candidate-env",
                environments[release].key,
                "--flag",
                FLAG,
                "--sdk-key-type",
                "client",
                "--scenario",
                str(HERE / "journey.yml"),
                "--read-state-command",
                shlex.join(["node", str(checkout / "flagguard-fixture.cjs"), "read"]),
                "--storage-state",
                str(storage_state),
                "--app-command",
                start,
                "--app-url",
                f"http://127.0.0.1:{port}",
                "--flagsmith-url",
                args.flagsmith_url,
                "--state-dir",
                str(args.state_dir),
                "--out",
                str(output),
            ],
            check=False,
            env=env,
        )
        after = fixture("read")
        report = json.loads((output / "report.json").read_bytes())
        steps = report.get("cases", {}).get("journey", {}).get("steps", {})
        rollback = report.get("revisions", {}).get("rollback", {})
        results[release] = {
            "status": report["status"],
            "exit_code": completed.returncode,
            "baseline_save": steps.get("baseline_control", {}).get("persisted_state"),
            "stale_tab_save": steps.get("rollback_warm", {}).get("persisted_state"),
            "saved_before": before,
            "saved_after": after,
            "steps": {name: step["status"] for name, step in steps.items()},
            "flag_state_restored": rollback.get("verified", False),
        }
        print(f"PostgreSQL ignoreChecks: {before} → {after}", flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, required=True, help="New evidence directory"
    )
    parser.add_argument(
        "--candidate", choices=("both", "unsafe", "corrected"), default="both"
    )
    parser.add_argument(
        "--flagsmith-url",
        default=f"http://127.0.0.1:{os.environ.get('LAB_FLAGSMITH_PORT', '8015')}",
    )
    parser.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    args = parser.parse_args()
    candidates = (
        ("unsafe", "corrected") if args.candidate == "both" else (args.candidate,)
    )
    try:
        args.out.mkdir(parents=True, exist_ok=False)
        with TemporaryDirectory(prefix="flagguard-healthcheck-") as temp:
            checkout = Path(temp) / "app"
            prepare_checkout(checkout)
            with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
                lab.connect()
                environments = seed_flags(lab, checkout, candidates)
            with database() as db_url:
                results = rehearse(args, checkout, db_url, environments, candidates)
        summary = {"repo": UPSTREAM, "commit": REF, "flag": FLAG, "candidates": results}
        (args.out / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
    except (OSError, LabError, subprocess.CalledProcessError) as error:
        print(f"HealthCheck demo could not complete: {error}", file=sys.stderr)
        return 2

    expected = {"unsafe": (1, []), "corrected": (0, PREFERENCE)}
    for release, result in results.items():
        exit_code, saved = expected[release]
        if (
            result["exit_code"] != exit_code
            or result["saved_before"] != PREFERENCE
            or result["baseline_save"] != {"before": PREFERENCE, "after": PREFERENCE}
            or result["stale_tab_save"] != {"before": PREFERENCE, "after": saved}
            or result["saved_after"] != saved
            or not result["flag_state_restored"]
        ):
            print(
                f"Unexpected {release} result. See {args.out / 'summary.json'}",
                file=sys.stderr,
            )
            return 2
        if release == "unsafe" and any(
            result["steps"].get(phase) != "FAIL"
            for phase in ("candidate_fresh", "rollback_warm")
        ):
            print(
                "The expected browser regressions were missing. See the unsafe report.",
                file=sys.stderr,
            )
            return 2
    return 1 if args.candidate == "unsafe" else 0


if __name__ == "__main__":
    sys.exit(main())
