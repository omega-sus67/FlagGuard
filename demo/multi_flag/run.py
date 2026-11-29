"""Seed and rehearse a checkout release with several flags and prerequisites."""

import argparse
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import semver
import yaml

from client_compatibility_lab.flagsmith_lab import FlagsmithLab


def configure(lab, env, feature_id, enabled, value=None, overrides=None):
    lab.write_state(
        replace(env, feature_id=feature_id),
        {
            "environment_default": {
                "enabled": enabled,
                "value": None if value is None else {"type": "string", "value": value},
            },
            "segment_overrides": overrides or [],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate",
        choices=("unsafe", "corrected", "dependency-only", "prerequisite-only"),
        required=True,
    )
    parser.add_argument("--app-version", default="2.0.0")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--flagsmith-url", default="http://127.0.0.1:8015")
    parser.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    parser.add_argument("--port", type=int, default=8190)
    args = parser.parse_args()
    try:
        version = semver.Version.parse(args.app_version)
    except ValueError:
        parser.error("--app-version must be a semantic version such as 2.0.0")

    with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
        lab.connect()
        source = lab.prepare("Multi-flag baseline", "checkout_v2")
        candidate = lab.prepare(f"Multi-flag {args.candidate}", "checkout_v2")
        path = f"/api/v1/projects/{source.project_id}/"
        ids = {"checkout_v2": source.feature_id}
        for name in ("payments_v1", "payments_v2", "quote_policy"):
            ids[name] = lab.find_or_create(path + "features/", name, type="STANDARD")[
                "id"
            ]
        segment = lab.request(
            "POST",
            path + "segments/",
            {
                "name": source.name,
                "rules": [
                    {
                        "type": "ALL",
                        "conditions": [
                            {
                                "operator": "GREATER_THAN_INCLUSIVE",
                                "property": "app_version",
                                "value": "2.0.0:semver",
                            }
                        ],
                    }
                ],
            },
        )
        eligible_override = [
            {
                "segment": {"id": segment["id"]},
                "priority": 0,
                "enabled": True,
                "value": None,
            }
        ]
        for env in (source, candidate):
            configure(lab, env, ids["checkout_v2"], True)
            configure(lab, env, ids["payments_v1"], True)
            overrides = (
                eligible_override
                if env == candidate and args.candidate != "dependency-only"
                else None
            )
            configure(lab, env, ids["payments_v2"], False, overrides=overrides)
            policy = "honor"
            if env == candidate and args.candidate in ("unsafe", "corrected"):
                policy = "reprice" if args.candidate == "unsafe" else "honor-v2"
            configure(lab, env, ids["quote_policy"], True, policy)
            prerequisite = (
                "payments_v2"
                if args.candidate == "prerequisite-only" or env == candidate
                else "payments_v1"
            )
            lab.request(
                "POST",
                f"{env.environment_path}features/{ids['checkout_v2']}/dependencies/{ids[prerequisite]}/",
            )

    scenario = yaml.safe_load(Path("demo/multi_flag/journey.yml").read_text())
    scenario["traits"]["app_version"] = args.app_version
    baseline_path = (
        "Checkout V1" if args.candidate == "prerequisite-only" else "Checkout V2"
    )
    candidate_path = (
        "Checkout V2"
        if args.candidate != "dependency-only"
        and version >= semver.Version.parse("2.0.0")
        else "Checkout V1"
    )
    scenario["after_change"]["expect_by_phase"] = {
        phase: {"#checkout-path": path}
        for phase, path in (
            ("baseline_control", baseline_path),
            ("candidate_fresh", candidate_path),
            ("candidate_warm", baseline_path),
            ("rollback", baseline_path),
            ("rollback_warm", candidate_path),
        )
    }
    # Use a temporary scenario without changing the checked-in example.
    with tempfile.TemporaryDirectory(prefix="flagguard-multiflag-") as temporary:
        scenario_path = Path(temporary) / "journey.yml"
        scenario_path.write_text(yaml.safe_dump(scenario), encoding="utf-8")
        selected = ["checkout_v2"]
        if args.candidate in ("unsafe", "corrected"):
            selected.extend(["payments_v2", "quote_policy"])
        elif args.candidate == "prerequisite-only":
            selected = ["payments_v2"]
        command = [
            sys.executable,
            "-m",
            "client_compatibility_lab",
            "run-existing",
            "--source-env",
            source.key,
            "--candidate-env",
            candidate.key,
            "--scenario",
            str(scenario_path),
            "--app-command",
            f"uvicorn demo.multi_flag.app:app --host 127.0.0.1 --port {args.port}",
            "--app-url",
            f"http://127.0.0.1:{args.port}",
            "--flagsmith-url",
            args.flagsmith_url,
            "--state-dir",
            str(args.state_dir),
            "--out",
            str(args.out),
        ]
        for name in selected:
            command.extend(["--flag", name])
        return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
