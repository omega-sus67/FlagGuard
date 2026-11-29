# FlagGuard

Rehearse a Flagsmith release while users are mid-workflow. FlagGuard runs your browser journey before a flag change, after publication, and after rollback. It checks both fresh tabs and tabs that were already open.

## HealthCheck demo

In EddieHub’s HealthCheck, a Flagsmith flag controls which repository checks a user can hide. The candidate adds **Branches**. The unsafe version also removes **Default Branch** from the form. Once a tab has opened that form, clicking **Save** can erase a saved opt-out even after Flagsmith restores the original flag.

| After rollback | Fresh tab | Tab opened before rollback | Saved preference before and after clicking Save in the old tab |
| --- | --- | --- | --- |
| Unsafe candidate | Pass | Fail | `["defaultBranch"]` → `[]` |
| Corrected candidate | Pass | Pass | `["defaultBranch"]` → `["defaultBranch"]` |

![HealthCheck settings in an already-open tab after rollback. The Default Branch option is missing.](demo/healthcheck/evidence/healthcheck-rollback.png)

The demo uses a pinned checkout of HealthCheck, a synthetic account, and a temporary PostgreSQL database. One SDK configuration line points the test app at FlagGuard. Both candidates are demo flag values. [Recorded evidence](demo/healthcheck/evidence/healthcheck.json) · [Upstream app](https://github.com/EddieHubCommunity/HealthCheck/tree/c92d0141ff1290dfaa326099281ef6bebbd9e736) · [Upstream license](demo/healthcheck/evidence/HealthCheck-LICENSE)

## Capabilities

- **Rehearse a release in isolation.** Copy the source Flagsmith environment, apply selected non-multivariate flags and prerequisite changes in the clone, then restore the baseline and verify each flag's revision chain.
- **Test a complete baseline.** Open and finish the workflow before publication. A failed baseline blocks the candidate.
- **Check sessions across changes.** Run the same journey in fresh tabs and tabs held open through publish or rollback. Record the flag response the app's SDK actually received.
- **Verify persisted state.** Optionally run a read-only command around a browser action to check what the app saved.
- **Review evidence in CI.** Each run writes HTML and JSON reports, screenshots, and Playwright traces. The workflow uploads both HealthCheck outcomes and checks the passing candidate's revision chain and input hashes in a dry-run promotion job. [GitHub Actions workflow](.github/workflows/compatibility.yml)

## Setup and replay

Install Git, Docker with Compose, Python 3.12, and [uv](https://docs.astral.sh/uv/getting-started/installation/) on Linux, macOS, or WSL. The HealthCheck demo also needs Node.js 24 and npm. It fetches the pinned upstream app over the network and uses a dedicated local Flagsmith stack.

Run from the repository root.

```bash
uv sync --frozen
uv run --frozen playwright install chromium
docker compose up -d --wait --wait-timeout 180
uv run --frozen python -m demo.healthcheck.run --out artifacts/healthcheck
```

Open `artifacts/healthcheck/unsafe/index.html` and `artifacts/healthcheck/corrected/index.html`. The comparison exits `0` when both candidates show their expected outcomes. Use a new output directory for each run. To run an individual candidate, add `--candidate unsafe` or `--candidate corrected`. Individual runs exit `0` for pass, `1` for a failed check, or `2` for a run error.

The Flagsmith dashboard is at `http://127.0.0.1:8015`. After the first demo run, sign in as `client-lab@example.test` with the password in `.client-lab/flagsmith-password`. If Chromium needs system libraries on Linux, install it with `uv run --frozen playwright install --with-deps chromium`. Stop the local stack with `docker compose stop`.

## Use with your app

1. **Choose flags and two environments** in the same Flagsmith project. For an existing installation, set `FLAGGUARD_MANAGEMENT_API_KEY` to an organization key that can read the project and create and update the rehearsal environment. Use `uv run --frozen flagguard inspect --project-id 1` to find environment SDK keys and flag names, replacing `1` with your project ID.
2. **Configure a local test instance of your app.** Read `FLAGSMITH_ENVIRONMENT_KEY` and `FLAGSMITH_API_URL` from the process environment. FlagGuard provides the clone's key and the observer's loopback URL. Use the journey’s test identity and traits in SDK evaluations. FlagGuard passes these as `FLAGGUARD_IDENTITY` and JSON `FLAGGUARD_TRAITS`. Use `--sdk-key-type client` for apps that expose the key to the browser, and `--storage-state PATH` if the test needs an authenticated Playwright session.
3. **Describe the workflow in YAML.** Use the checkout example to capture a value before the flag changes and verify it after an action. For a workflow that modifies a shared record, set `baseline_open` to an equivalent, separately seeded fixture. Use `after_change.expect_by_phase` for assertions whose expected text depends on when a tab was opened. HealthCheck uses `--read-state-command`, `wait_after_first_click`, and `expected_state` to check PostgreSQL as soon as the Save completes. [Checkout journey](demo/external/journey.yml) · [HealthCheck journey](demo/healthcheck/journey.yml)

The following command uses the bundled checkout test app. Set `SOURCE_SDK_KEY` and `CANDIDATE_SDK_KEY` to the two environments' SDK keys, or replace the app command, URL, flag, and scenario to start your own test app.

```bash
uv run --frozen flagguard run-existing \
  --flagsmith-url http://127.0.0.1:8015 \
  --source-env "$SOURCE_SDK_KEY" --candidate-env "$CANDIDATE_SDK_KEY" \
  --flag checkout_release_config --scenario demo/external/journey.yml \
  --app-command 'uvicorn demo.external.app:app --host 127.0.0.1 --port 8101' \
  --app-url http://127.0.0.1:8101 --out artifacts/existing-run
```

Repeat `--flag` for each flag in a release. FlagGuard follows prerequisite and dependent relationships in both environments and observes their values together. If an associated flag also differs between source and candidate, add it explicitly with `--flag`. Changes to unrelated flags are outside the rehearsal.

For a complete multi-flag example on the local stack, run:

```bash
uv run --frozen python -m demo.multi_flag.run \
  --candidate corrected --app-version 2.0.0 --out artifacts/multi-flag-corrected
uv run --frozen python -m demo.multi_flag.run \
  --candidate unsafe --app-version 2.0.0 --out artifacts/multi-flag-unsafe
```

The example checks the displayed Checkout V1 or V2 path for each browser phase as well as the charged amount. The corrected example exits `0`. The unsafe example exits `1` after a checkout opened before publication is charged more than its quoted price. Both reports include the changes to `checkout_v2`, `payments_v2`, and `quote_policy`, the observed values of their prerequisite context, and `operations.json` with the verified write order and per-flag revisions. The `--candidate dependency-only` option rehearses a prerequisite swap without changing flag values. The `--candidate prerequisite-only` option changes a prerequisite's value and observes its unselected dependent. Use `--app-version 1.9.0` to exercise the legacy path.

To seed and run the single-flag checkout example on the local stack in one command, use `uv run --frozen python -m demo.run_existing --candidate honor-quote --out artifacts/checkout`. Use `reprice` and a fresh output directory for the failing candidate.

### Supported integrations

FlagGuard rehearses selected non-multivariate flags and native prerequisite changes on installations that support environment cloning, versioning, and the experimental flag update API. It rejects changes to related flags that were omitted from the release, multivariate flags in the dependency graph, and custom flag-reference segment rules. The app must use remote identity evaluation through the observer during the journey, so cached-only or local evaluations cannot supply the required evidence. Python and HealthCheck’s JavaScript SDK have been exercised. Use test data and a disposable backend. For authenticated journeys, keep the Playwright storage-state file outside the repository. Writes occur sequentially in the clone, so reports distinguish the verified baseline, candidate, and rollback from the transition between them. If a write outcome is ambiguous, the run exits `2` and leaves the clone and operation journal for inspection. Rehearsal clones remain in Flagsmith after the run. Identity-specific overrides are not copied into the clone.

## Repository layout

| Path | Contents |
| --- | --- |
| `client_compatibility_lab/` | FlagGuard CLI, SDK observer, browser runner, and report templates |
| `demo/healthcheck/` | HealthCheck runner, test fixture, scenario, and recorded evidence |
| `demo/multi_flag/` | Checkout example with several flags and a prerequisite swap |
| `demo/` | Checkout examples, sample flag values, and archived client builds |
| `tests/` | Unit tests. Run with `uv run --frozen python -m unittest discover -s tests` |
| `.github/workflows/` | Browser rehearsal and dry-run promotion gate |
