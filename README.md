# Client Compatibility Lab

Check what a Flagsmith remote-config change does to client builds that have already shipped. The lab runs two archived checkout builds in Chromium, captures the config each browser actually received, and checks the visible delivery fee and checkout button. One Python command writes an HTML report, JSON results, screenshots, and Playwright traces.

## Run locally

Use Linux, macOS, or WSL with Docker Compose, Python 3.12, and [uv](https://docs.astral.sh/uv/getting-started/installation/). The Compose setup is for a dedicated local Flagsmith instance.

```bash
uv sync --frozen
uv run --frozen playwright install chromium
docker compose up -d --wait

uv run --frozen python -m client_compatibility_lab run \
  --candidate demo/candidates/fixed.yml --out artifacts/fixed
```

Open `artifacts/fixed/index.html`. The first run sets up a local Flagsmith admin, and each run seeds a fresh candidate environment. The Flagsmith dashboard is at `http://127.0.0.1:8015`. Sign in as `client-lab@example.test` using the generated password in `.client-lab/flagsmith-password`. Keep the password file with the local Compose database across runs. On Linux, if Chromium reports missing system libraries, install them with `uv run --frozen playwright install --with-deps chromium`.

## Replay the other candidates

```bash
uv run --frozen python -m client_compatibility_lab run \
  --candidate demo/candidates/bad.yml --out artifacts/bad

uv run --frozen python -m client_compatibility_lab run \
  --candidate demo/candidates/legacy-only.yml --out artifacts/legacy-only
```

| Candidate | v1.9.0 | v2.0.0 | v1.9.0 without a version trait | Exit |
| --- | --- | --- | --- | --- |
| Bad | Checkout blocked | Pass | Checkout blocked | 1 |
| Fixed | Pass with legacy payload | Pass with new payload | Pass with legacy payload | 0 |
| Legacy-only control | Pass | Checkout works, but the new-payload check fails | Pass | 1 |

Use a new output directory for each run. Setup or evaluation errors exit `2`. Fresh synthetic identities isolate cases, and the missing-version case removes the version header before the gateway forwards the request to Flagsmith.

## Customize it

- Edit [the client manifest](demo/clients.yml) to register a trusted ZIP with an `index.html`, its SHA-256 digest, and the CSS selectors and payload the case expects. Asset paths are relative to the build root. Each client supplies its baked-in version in `X-Client-Version` when requesting `/api/checkout-config`.
- Edit [the candidate files](demo/candidates/) to change the flag, default JSON or semantic-version override. Flagsmith performs the evaluation. The FastAPI gateway returns the resolved JSON to the client.
- To change the sample clients, edit [their source](demo/client/) and run `uv run --frozen python demo/freeze_builds.py`. Update the manifest with the digests the script prints. Use the same archives for any comparison.

The [manual GitHub Actions workflow](.github/workflows/compatibility.yml) uploads browser evidence even when compatibility fails. Its dependent dry-run job verifies the exact tested candidate file on success. The [project plan](docs/client%20compatability%20lab/execution-plan.md) and [demo storyboard](docs/client%20compatability%20lab/demo.md) cover the hackathon submission.

Stop the local containers with `docker compose stop`.
