"""Seed example environments and run the existing-project integration."""

import argparse
import subprocess
import sys
from pathlib import Path

from client_compatibility_lab.flagsmith_lab import FlagsmithLab
from client_compatibility_lab.models import Candidate, read_input


def main():
    parser = argparse.ArgumentParser(
        description="Run the existing-project checkout example"
    )
    parser.add_argument(
        "--candidate", choices=("honor-quote", "reprice"), default="honor-quote"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--flagsmith-url", default="http://127.0.0.1:8015")
    parser.add_argument("--state-dir", type=Path, default=Path(".client-lab"))
    parser.add_argument("--port", type=int, default=8170)
    args = parser.parse_args()

    baseline, _ = read_input(Path("demo/releases/baseline.yml"), Candidate)
    candidate, _ = read_input(Path(f"demo/releases/{args.candidate}.yml"), Candidate)
    with FlagsmithLab(args.flagsmith_url, args.state_dir) as lab:
        lab.connect()
        source = lab.seed("existing example baseline", baseline)
        desired = lab.seed(f"existing example {args.candidate}", candidate)

    command = [
        sys.executable,
        "-m",
        "client_compatibility_lab",
        "run-existing",
        "--source-env",
        source["key"],
        "--candidate-env",
        desired["key"],
        "--flag",
        candidate.flag,
        "--scenario",
        "demo/external/journey.yml",
        "--app-command",
        f"uvicorn demo.external.app:app --host 127.0.0.1 --port {args.port}",
        "--app-url",
        f"http://127.0.0.1:{args.port}",
        "--flagsmith-url",
        args.flagsmith_url,
        "--state-dir",
        str(args.state_dir),
        "--out",
        str(args.out),
    ]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
