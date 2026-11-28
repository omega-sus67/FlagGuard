# Client Compatibility Lab Technical Stack and Architecture

## Rollout rehearsal

The Python `rehearse` command runs a single feature through three Flagsmith revisions. The existing `run` command still provides the payload compatibility checks described below.

```mermaid
flowchart LR
    YAML["Baseline, candidate and client manifest"] --> CLI["Python rehearsal"]
    CLI -->|"Publish and read back revisions"| FM["Self-hosted Flagsmith"]
    FM -->|"Environment document"| SDK["Flagsmith Python SDK"]
    SDK -->|"Canary and holdback identities"| CLI
    CLI -->|"Open, hold and submit checkouts"| PW["Playwright and frozen builds"]
    PW -->|"Quote and order requests"| API["FastAPI sandbox"]
    API -->|"Evaluate identity and version trait"| FM
    API -->|"Quote and order receipt"| PW
    PW --> REPORT["HTML, JSON, screenshots and traces"]
    CLI -->|"Revision and rule evidence"| REPORT
    REPORT --> CI["CI dry-run gate"]
```

The SDK reads the environment document once to select test identities. Every quote and order then reads the live flag remotely with transient traits. Open Chromium contexts survive the candidate publication and rollback. The gateway stores each quote by its synthetic identity and version and returns an idempotent receipt. The report uses the browser network response to verify amounts and uses the Management API to verify the state, segment rule, and revision chain.

[Run the rehearsal](../../README.md) · [Demo storyboard](demo.md)

The lab has two execution paths. The runner seeds Flagsmith from a versioned candidate. The actual client builds fetch settings through a thin FastAPI gateway and render checkout. Playwright observes what those builds received and did. The report ties that evidence to the candidate file and client archives.

[Product idea](idea.md) · [Execution plan](execution-plan.md) · [Demo storyboard](demo.md)

## System architecture

```mermaid
flowchart TB
    Author["Developer or GitHub Actions"] -->|"Python CLI"| Runner["Candidate and test runner"]
    Manifest["Client manifest and archived builds"] --> Runner
    Candidate["Versioned candidate file"] --> Runner
    Runner -->|"Apply and read back candidate"| Flagsmith["Self-hosted Flagsmith"]
    Runner -->|"Open archived v1 and v2 builds"| Browser["Playwright browser contexts"]
    Browser -->|"Load build and request config"| Gateway["FastAPI build and config gateway"]
    Gateway -->|"Resolve config via Python SDK"| Flagsmith
    Flagsmith -->|"Persist configuration"| DB[("Flagsmith PostgreSQL")]
    Browser -->|"Response, DOM assertions, screenshot, trace"| Report["HTML and JSON report"]
    Runner -->|"Digests and run metadata"| Report
```

Flagsmith and PostgreSQL run in Docker Compose with the gateway. The runner and Chromium can run on the host or in the CI runner with access to the stack. Serve the lab on localhost in the demo. The config gateway serves both archived client sites and the same-origin config endpoint. The report is static and can be extracted from an artifact and opened locally.

## Stack choices

| Layer | Proposed choice | Role |
| --- | --- | --- |
| Runner and gateway | Python 3.12, FastAPI, Uvicorn | One Python project for the test orchestrator and lightweight gateway. Use a synchronous FastAPI handler for blocking SDK requests. |
| Feature config | Official Flagsmith Python SDK and self-hosted open-source Flagsmith | Use remote identity evaluation for the initial demo so config edits can be read without waiting for local SDK refresh. Resolve the flag with a supplied version trait and decode the JSON once. [Flagsmith server-side SDK](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/server-side#get-flags-for-an-identity) |
| Candidate administration | Python HTTP client against the Flagsmith Management API, or pinned official CLI behind a small adapter | Bootstrap the test project, apply the default and optional segment override, and read back the result. Verify exact write and read formats during the integration spike. [Flagsmith Management API](https://docs.flagsmith.com/integrating-with-flagsmith/flagsmith-api-overview/management-api) · [Flagsmith CLI](https://github.com/Flagsmith/flagsmith-cli#commands) |
| Browser execution | Playwright for Python with Chromium | One independent context per case, request/response observation, DOM assertions, screenshots, and trace archives. [Playwright browser contexts](https://playwright.dev/python/docs/browser-contexts) · [Playwright traces](https://playwright.dev/python/docs/trace-viewer) |
| Inputs and evidence | YAML input, Pydantic validation, `hashlib`, JSON results | Make the cases reusable. Verify archive digests and hash the exact candidate bytes. Validate inputs before applying a candidate. |
| UI | HTML and CSS in the two example clients, Jinja2 for the static report | Separate frozen clients and a self-contained report with selectable evidence. Use visible fee and button state as test assertions. |
| Packaging | Docker Compose, pinned Python dependencies and browser install, GitHub Actions | Reproduce the stack and run the same CLI in local development and CI. Pin concrete dependency versions after the first verified integration run. [Flagsmith Docker deployment](https://docs.flagsmith.com/deployment-self-hosting/hosting-guides/docker) |

## Input and API contracts

### Client manifest

The manifest owns the test matrix. Keep expected payload shapes here or in the registered smoke check so expectations stay fixed while candidates change. This is an example of the planned format.

```yaml
builds:
  legacy:
    version: "1.9.0"
    archive: "builds/checkout-v1.9.0.zip"
    sha256: "<sha256-of-legacy-archive>"
  current:
    version: "2.0.0"
    archive: "builds/checkout-v2.0.0.zip"
    sha256: "<sha256-of-current-archive>"

cases:
  - id: legacy-build
    build: legacy
    check: "checkout_smoke"
    expected_payload: legacy
  - id: current-build
    build: current
    check: "checkout_smoke"
    expected_payload: new
  - id: legacy-without-version
    build: legacy
    check: "checkout_smoke"
    expected_payload: legacy
    omit_version_header: true
```

Each check comes from the trusted project under test. The framework supplies the browser and captured config, while the project supplies its journey assertions. The reference checkout check expects a visible **$4.99** fee and enabled **Checkout** button. The case’s expected payload checks whether the release is routing the intended config shape as well.

### Candidate file

A full candidate contains the flag key, enabled state, default JSON, and any segment override, including its complete rule. The minimal fixed candidate is shown below. This is the lab’s input format.

```yaml
flag: delivery_checkout_config
enabled: true
default: {delivery_fee_cents: 499}
override:
  rule:
    trait: app_version
    operator: "SemVer >="
    value: "2.0.0"
  payload: {delivery: {fee_cents: 499}}
```

The bad and legacy-only files use their respective defaults and omit the override. Translate the candidate to the chosen Management API or CLI contract, then compare the configured default, enabled state, and complete override with the input. Run with a fresh CI stack or a run-owned test environment. When reusing an environment locally, reconcile the previous lab-owned override so the new candidate is evaluated alone. A readback mismatch fails the run. [Flagsmith management API](https://docs.flagsmith.com/integrating-with-flagsmith/flagsmith-api-overview/management-api) · [Flagsmith SemVer operators](https://docs.flagsmith.com/flagsmith-concepts/segments/segment-rule-operators)

### Config gateway

| Input or output | Contract |
| --- | --- |
| Route | `GET /api/checkout-config`, same origin as the two built clients |
| Identity | Fresh opaque synthetic ID per Playwright case, provided with the lab request |
| Build version | Each frozen client sends its baked-in version in `X-Client-Version`. The omission case removes that header before the request reaches the gateway. |
| SDK call | Resolve the identity with `app_version` when present. Use a fresh identity with no version trait for the omitted case. |
| Response | HTTP 200 with the JSON shape returned by Flagsmith. Add a demo observation header such as `X-Lab-Evaluated-App-Version` with the supplied version or `missing`. |
| Errors | Return a clear config error for failed SDK calls, disabled or missing flag, or invalid JSON. Report the case as `ERROR`. |

The gateway forwards identity traits and preserves the resolved payload shape. Playwright captures the response the page consumed. The separate observation header records what the gateway evaluated, including the deliberate omission. This is especially useful because Flagsmith remote evaluation normally combines request traits with previously persisted traits. [Flagsmith trait behavior](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/server-side#when-running-in-remote-evaluation-mode) · [Playwright request handling](https://playwright.dev/python/docs/network)

### Runner, results, and exit status

1. Read the candidate bytes, compute their SHA-256, and verify the build archive digests from `clients.yml`.
2. Apply the candidate and verify the Flagsmith readback. Serve the verified client archives.
3. Open each case in its own Playwright context. Wait for the page’s config response, capture the payload and observation header, and assert the rendered state. Retain an image and trace for each case used in the demo.
4. Write `report.json` with candidate digest, verified build digests, test environment, intended and observed version, payload shape and body, UI assertion results, and artifact paths. Render `index.html` from the same JSON.
5. Exit `0` if all checks pass, `1` if any compatibility or rollout assertion fails, or `2` if setup, candidate verification, or an evaluation error makes the run invalid. Emit partial evidence on errors when available.

Use a new run output directory so evidence can be compared across candidates. Keep Flagsmith management credentials in the seeder and SDK configuration in the gateway environment. The browser receives the checkout payload and version evidence. Store fixtures and reports using synthetic data.

## Planned repository layout

```text
client_compatibility_lab/
  gateway.py                  FastAPI build and config serving
  runner.py                   candidate and browser orchestration
  candidate.py                seed and read back the managed flag
  report.py                   JSON and HTML from the same result
demo/
  builds/                     frozen v1.9.0 and v2.0.0 archives
  candidates/                 bad, fixed, and legacy-only candidate files
  clients.yml                 sample build and case manifest
  checks/                     sample checkout smoke check
compose.yaml
.github/workflows/compatibility.yml
```

Proposed CLI entry point after stack bootstrap:

```bash
python -m client_compatibility_lab run \
  --clients demo/clients.yml \
  --candidate demo/candidates/fixed.yml \
  --out artifacts/fixed
```

The same command takes the bad or legacy-only file. The CI handoff verifies the candidate file digest emitted by the runner and preserves the reports from all outcomes.
