# FlagGuard

A user opens Settings, the team rolls back a feature flag, and clicking **Save** in the old tab can still erase a saved preference. FlagGuard rehearses that sequence on a clone of a self-hosted Flagsmith environment before a release.

In EddieHub’s HealthCheck app, we changed the list of optional repository checks. After rollback, **a fresh tab passed while an already-open tab failed**. The corrected flag preserved the preference in both tabs.

| HealthCheck after rollback | Fresh tab | Already-open tab | Stored preference across Save in the already-open tab |
| --- | --- | --- | --- |
| Unsafe candidate | Pass | Fail | `["defaultBranch"]` → `[]` |
| Corrected candidate | Pass | Pass | `["defaultBranch"]` → `["defaultBranch"]` |

![HealthCheck settings after rollback in a tab opened with the unsafe flag. The Default Branch checkbox is missing.](docs/evidence/healthcheck-rollback.png)

[See the recorded evidence](docs/evidence/healthcheck.json) · [Read the HealthCheck walkthrough](docs/flagguard-healthcheck.md)

## Run locally

Use Git, Docker Compose, Node.js 24 with npm, Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/) on Linux, macOS or WSL. From a clean checkout, run:

```bash
uv sync --frozen
uv run --frozen playwright install chromium
docker compose up -d --wait --wait-timeout 180
uv run --frozen python -m demo.healthcheck.run --out artifacts/healthcheck
```

Open `artifacts/healthcheck/unsafe/index.html` and `artifacts/healthcheck/corrected/index.html`. The combined command exits zero when it reproduces both expected outcomes. Each report shows the result for a fresh tab and a tab held open through rollback, the Flagsmith revision, and PostgreSQL reads on either side of Save. Use a new output directory for each replay.

The helper fetches a pinned upstream checkout, routes its existing SDK through FlagGuard, and provisions a temporary PostgreSQL database and authenticated test session. The dedicated Compose stack keeps its login in `.client-lab/`. On Linux, if Chromium needs system libraries, run `uv run --frozen playwright install --with-deps chromium`.

## Use an existing Flagsmith project

Use a test instance of the app and synthetic data. The source and candidate environments must be in the same Flagsmith project. Put an organisation management API key in the `FLAGGUARD_MANAGEMENT_API_KEY` environment variable. For the dedicated local Compose demo, the lab login created above is also supported.

```bash
uv run --frozen flagguard inspect \
  --flagsmith-url http://127.0.0.1:8015 --project-id 1
```

Choose the source and candidate SDK keys from the output. Define a YAML journey like [the checkout example](demo/external/journey.yml), then run:

```bash
uv run --frozen flagguard run-existing \
  --flagsmith-url http://127.0.0.1:8015 \
  --source-env SOURCE_SDK_KEY --candidate-env CANDIDATE_SDK_KEY \
  --flag checkout_release_config --scenario demo/external/journey.yml \
  --app-command 'uvicorn demo.external.app:app --host 127.0.0.1 --port 8101' \
  --app-url http://127.0.0.1:8101 --out artifacts/existing-run
```

FlagGuard starts the app with the cloned environment's SDK key in `FLAGSMITH_ENVIRONMENT_KEY` and the local observer URL in `FLAGSMITH_API_URL`. It creates a server-side key by default. Use `--sdk-key-type client` if the app passes the key to the browser. The app must read both settings and send the scenario's selected identity and traits when evaluating the flag. You can use a YAML request header or pass a pre-authenticated test session with `--storage-state`.

The command clones the source environment and changes the selected flag in the clone to match the candidate. It finds a synthetic identity affected by the change, runs the journey, then restores and verifies the clone. The HTML and JSON report include the flag snapshots, browser checks, observed SDK requests, screenshots and traces. Exit codes are `0` for pass, `1` for a failed assertion, and `2` for an execution or observation error.

The tested integration supports **remote identity evaluation** using POST `/api/v1/identities/` from a local application process. Python and the JavaScript SDK used in HealthCheck have both been exercised. Every preparation and completion step must make a matching request through the observer. A cached result or missing request produces an error. Source and candidate must be in one project, and the selected flag must be a non-multivariate flag supported by Flagsmith's experimental update endpoint. The clone and its snapshots remain available after the run. See [existing-project integration](docs/flagguard-existing-projects.md) for the scenario format and current limits.

## Bundled compatibility rehearsal

1. **Prepare the sandbox.** Create one environment for the run, enable Flagsmith Feature Versioning v2, and publish the baseline. Create an `ALL` segment combining `app_version SemVer >= 2.0.0` and a 25% identity split.
2. **Find the witnesses.** Use the official Python SDK to evaluate the environment document and find a canary and a holdback before publishing. Reuse the canary identity in the legacy and missing-version cases so the version trait is the only targeting difference. Every tested quote and first submission calls the **remote** Flagsmith SDK API. The lab checks the reason and payload that Flagsmith returned.
3. **Publish with checkouts open.** Open the archived clients and capture their baseline quotes. Publish the candidate in the same environment. Submit a fresh checkout and each original checkout, then compare the displayed total, the submitted quote ID, and the server receipt.
4. **Rehearse rollback.** Republish the baseline as a new Flagsmith revision. Verify the version history and state readback, then check a fresh checkout and a canary checkout that received its quote before rollback.

Each report includes the archive SHA-256, Flagsmith revision chain, matched segment or default, quote and receipt, screenshots, and Playwright traces. Rehearsals use a dedicated lab environment and in-memory sandbox orders. If the revision or targeting rule unexpectedly changes during the rehearsal, the run fails and the lab checks attribution before attempting recovery. [Feature Versioning](https://docs.flagsmith.com/managing-flags/feature-versioning) · [Segment rule operators](https://docs.flagsmith.com/flagsmith-concepts/segments/segment-rule-operators)

The [manual GitHub Actions workflow](.github/workflows/compatibility.yml) runs either rehearsal candidate and uploads evidence on success or failure. The downstream dry-run gate requires passing receipts, verified rollback, and matching input digests.

## Configure a rehearsal

- Register trusted checkout archives, their digests, and expected prices in [the rehearsal manifest](demo/rehearsal.yml). The demo journey expects the quote and order API contract in [the sandbox gateway](client_compatibility_lab/checkout.py) and the checkout selectors in [the browser runner](client_compatibility_lab/rehearsal_browser.py).
- Use `--baseline` to change the baseline and `--clients` to use another manifest. Candidate configuration uses one flag with a default JSON object and a semantic-version override with an identity percentage split. [Example release files](demo/releases/)
- Run `uv run --frozen python demo/freeze_builds.py` after editing the demo clients and update the matching archive digests in the manifest. The source files define both the rehearsal archives and the original smoke-test archives. [Demo clients](demo/client/)

## Run a custom browser journey

The `journey` command starts a separate application against a fresh, dedicated Flagsmith environment. Supply a trusted Python file with two asynchronous functions. `prepare(page, url, identity)` opens the journey and returns the state to preserve. The runner calls `verify(page, state)` to check each journey. Raise an `AssertionError` when the behavior violates the expected result. Each function may optionally accept keyword-only `phase` and `cohort` arguments.

```bash
uv run --frozen python -m client_compatibility_lab journey \
  --candidate demo/releases/reprice.yml \
  --journey demo/external/journey.py \
  --app-command 'uvicorn demo.external.app:app --host 127.0.0.1 --port 8101' \
  --app-url http://127.0.0.1:8101 --version 2.0.0 \
  --out artifacts/custom-journey
```

Replace the candidate with `demo/releases/honor-quote.yml` and use a new output directory to run the corrected scenario. The standalone sample app reads `FLAGSMITH_ENVIRONMENT_KEY` and `FLAGSMITH_API_URL` from its environment. Its browser build is version 2.0.0, so the sample requires `--version 2.0.0`. The CLI also supplies `FLAGGUARD_IDENTITY` and `FLAGGUARD_APP_VERSION`, and passes the selected identity to the journey. The app must evaluate the flag for that identity and version for the candidate to affect the journey. The CLI finds canary and holdback identities and verifies both against the live flag. The journey must pass its supplied identity and version to the application and check its behavior. The CLI evaluates Flagsmith independently and cannot prove that the application used that evaluation without journey-specific evidence.

The output contains `report.json`, a portable `index.html`, the input files, screenshots, browser traces and the app log. Both cohorts run baseline, fresh and open candidate sessions, fresh rollback and sessions held open across rollback. The command restores and verifies the dedicated environment after the candidate check. The Flagsmith environment and segment remain available for inspection. It exits `0` on pass, `1` on a failed journey assertion and `2` on an execution error. The supplied Python journey and app command execute locally as trusted code. [Example journey](demo/external/journey.py) · [Example app](demo/external/app.py)

## Original payload compatibility check

The separate `run` command checks the legacy and new JSON payload formats against the original archives.

```bash
uv run --frozen python -m client_compatibility_lab run \
  --candidate demo/candidates/fixed.yml --out artifacts/smoke-fixed
```

| Candidate | v1.9.0 | v2.0.0 | v1.9.0 without a version trait | Exit |
| --- | --- | --- | --- | --- |
| Bad | Checkout blocked | Pass | Checkout blocked | 1 |
| Fixed | Pass with legacy payload | Pass with new payload | Pass with legacy payload | 0 |
| Legacy-only control | Pass | Checkout works, but the new-payload check fails | Pass | 1 |

Use the same command with `bad.yml` or `legacy-only.yml` and a fresh output path to replay the controls. The manifest specifies the archive digest, expected payload, and DOM checks. [Smoke-test manifest](demo/clients.yml) · [Smoke-test candidates](demo/candidates/) · [Demo storyboard](docs/client%20compatability%20lab/demo.md)

Stop the local containers with `docker compose stop`.
