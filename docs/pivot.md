# Strategic Pivot Blueprint: From Client Compatibility Lab to FlagGuard

**Date:** November 27, 2026
**Target Hackathon:** Toggle Wars: The Flagsmith Experimentation Hackathon (WeMakeDevs × Flagsmith)
**Target Track:** **Track 03 — Build on Open Source Flagsmith** (PS5 + GTA 6 bundle)
**Submission Deadline:** Sunday, November 29, 2026 at 8:00 PM IST (internal target: 6:00 PM IST)
**Purpose of this document:** Provide complete context, critique, architectural direction, and an actionable build specification so a coding agent can execute the pivot cleanly without guessing requirements.

---

## 1. Executive Summary

The committed prototype (**Client Compatibility Lab**, commit `2021568`) proved an important technical core: real self-hosted Flagsmith (`flagsmith/flagsmith:2.295.0`) + SHA-256 verified client builds + Playwright browser verification + GitHub Actions promotion gating. However, in its current form it will struggle to win Track 03 against senior developers using coding agents:

1. **It looks like a toy test fixture on video** (a 2-line checkout card powered by 5-line JS parsers and a static Jinja HTML report), and **the demo video is 25% of the judging score**.
2. **It is not drop-in reusable**: external apps must adopt custom gateway endpoints (`/api/checkout-config`), custom headers (`X-Lab-Identity`, `X-Client-Version`), a bespoke `candidate.yml` limited to 1 flag and 1 `SemVer >=` operator, and zipped static HTML bundles in `clients.yml`.
3. **Uncommitted WIP already points to a far stronger idea—but is half-wired**: `checkout.py`, `rehearsal_browser.py`, and `flagsmith_lab.py` drafts introduce **warm-session / mid-flight Flagsmith revision changes** (`quote_policy: hold` vs `reprice` under Feature Versioning v2 + 25% canary splits), which catches real distributed-state bugs rather than simple schema typos.

**The Pivot ("FlagGuard"):**
Evolve Client Compatibility Lab from a single-purpose zip-file Playwright script into **FlagGuard — a Drop-In Flagsmith Release Gate, Blast-Radius Proxy, and Warm-Session Chaos Lab** that:
- Sits transparently in front of *any* Flagsmith-backed app as a **standard Flagsmith SDK evaluation proxy** (zero custom app endpoints required).
- Reads **real Flagsmith Feature Versioning v2 revisions / environment diffs** (plus optional YAML candidates for CI) and **auto-generates** SemVer boundary, missing-trait, and deterministic canary-bucket test matrices.
- Completes and generalizes **warm-session mid-flight rehearsal** (catching in-flight state corruption like silent quote repricing when Flagsmith publishes a new revision mid-transaction).
- **Closes the loop back into Flagsmith**: flags unhealthy rollouts inside Flagsmith (via Feature Health webhooks where supported in OSS `2.295.0`, or automated Feature Versioning v2 rollback / environment tagging) and surfaces an **interactive Blast-Radius Studio UI** with live JSON contract diffs, side-by-side browser evidence, and one-click rule remediation.

---

## 2. Why We Are Pivoting (Audit of Current State & Hackathon Fit)

### 2.1 Hackathon Evaluation Reality
According to the Toggle Wars rubric:
- **Core Integration ("Delete Flagsmith" Test):** Flagsmith must do real architectural work; removing it should break the product’s core value.
- **Impact & Utility (Track 03):** Track 03 rewards self-hosted Flagsmith developer tooling, integrations, plugins, dashboards, and reusable components with clean setup and sane defaults.
- **Creativity:** Novel workflows or familiar engineering problems solved in a sharp, memorable way.
- **Demo Video (25% of score):** 2–3 minutes showing 15s of problem framing, mostly live working software, and explicit proof inside the Flagsmith UI.

### 2.2 Inventory of Current Repository (`2021568` + Uncommitted WIP)

| Layer | Current Files | What Works Today | Critical Gaps & Flaws |
| --- | --- | --- | --- |
| **Stack & Flagsmith** | `compose.yaml`, `flagsmith_lab.py`, `flagsmith capabilties.md` | Self-hosted `flagsmith:2.295.0` + Postgres 16; deterministic bootstrap (`0o600` password, `flock`); readback verification; `transient=True` SDK evaluation. | Every `run` leaks a new orphan Flagsmith environment & segment (`Candidate <label> <uuid>`); relies on unstable `/api/__future__/...` endpoint; `EXPERIMENTATION_ENABLED` is off; WIP `enable_versioning` / `publish_revision` is untested end-to-end. |
| **Schemas & Inputs** | `models.py`, `demo/clients.yml`, `demo/candidates/*.yml` | Strict Pydantic validation (`extra="forbid"`), SHA-256 verification of ZIPs and candidate bytes. | `Rule.operator` hardcodes `Literal["SemVer >="]`; supports only 1 flag and `dict` values; manual `expected_payload` per case duplicates Flagsmith rules; no Flagsmith environment/version diff ingestion. |
| **Gateway & Checkout WIP** | `gateway.py`, `checkout.py` *(uncommitted)* | Zip path-traversal checks; `checkout.py` models real `POST /api/quotes` -> `POST /api/orders` with `hold` vs `reprice` policy. | Tightly coupled to `/api/checkout-config` + `X-Lab-Identity`; `checkout.py` is **not wired into `__main__.py` or any runner**. Real apps cannot drop this in without rewriting SDK calls. |
| **Browser Runner & Rehearsal WIP** | `runner.py`, `rehearsal_browser.py` *(uncommitted)*, `demo/client/*` | Captures real HTTP status, headers, payload, DOM assertions, PNG screenshots, Playwright `.zip` traces (`artifacts/bad`, `fixed`, `legacy-only`). | `rehearsal_browser.py` is **unwired dead code**. Worse: `demo/releases/*.yml` uses `percentage: 25` (`PERCENTAGE_SPLIT`), and `rehearsal_browser.py` passes arbitrary synthetic `identity` values without ensuring the `canary` case actually hashes into the 25% bucket (~75% flaky failure risk once wired). |
| **Demo App & Report UI** | `demo/client/index.html`, `rehearsal.html`, `report.html` | Clean, readable static output. | Demo app looks like a 2-field form backed by 5-line `v1.9.0.js`/`v2.0.0.js`; report is a static Jinja `<details>` page—weak visual impact in a 2-minute video against rich interactive UIs. |
| **CI & Tests** | `.github/workflows/compatibility.yml` | Two-job CI (`compatibility` -> `dry-run-promotion`) preserving artifacts on failure and verifying SHA-256 on pass. | Only `workflow_dispatch` (never runs on `push`/`pull_request`); **zero unit or integration tests (`tests/` does not exist)**; doc folder has typo (`docs/client compatability lab/`). |

### 2.3 Competitive Risk Against Senior Devs + Coding Agents
Senior engineers using coding agents in 48–72 hours will submit polished interactive dashboards, VS Code plugins, AI Flagsmith agents, and observability trace annotators. A CLI tool whose demo inspects a 2-field HTML card inside zipped folders risks being dismissed as an over-engineered integration test rather than a reusable developer platform.

**What we MUST keep from our current codebase:**
- Our engineering rigor: SHA-256 integrity checks, `transient=True` trait isolation, Flagsmith readback assertions, real Chromium network capture + Playwright traces, and deterministic exit codes (`0`/`1`/`2`).
- Our WIP insight (`checkout.py` + `rehearsal_browser.py`): **testing mid-session live flag revisions against stateful user journeys**, not just cold page loads.

---

## 3. Target Architecture: FlagGuard

### 3.1 Core Positioning
**FlagGuard** is an open-source, self-hosted **Flagsmith Release Gate & Chaos Rehearsal Proxy** with two modes that share one engine:
1. **Drop-In Proxy & Shadow Mode (Zero App Code Changes):** Point any app's Flagsmith SDK (`api_url` / `FLAGSMITH_API_URL`) at FlagGuard instead of changing application endpoints. FlagGuard proxies to real Flagsmith, inspects live flag/identity evaluations, compares Revision `N` vs Revision `N+1` in shadow mode, detects schema drift/breaking removals, and captures OpenTelemetry-style evaluation traces.
2. **Automated Compatibility & Warm-Session Rehearsal Runner (Local Studio + CI Gate):** Pulls real Flagsmith Feature Versioning v2 revisions (or YAML candidates), auto-generates boundary + deterministic canary identities, drives real multi-step user journeys in Playwright across shipped client versions *and* across mid-session Flagsmith publishes, grades invariants, and **feeds failure signals directly back into Flagsmith**.

### 3.2 System Diagram

```mermaid
flowchart TB
    Dev["Developer / CI / Studio UI"] -->|"CLI or Web Studio"| Engine["FlagGuard Orchestrator"]
    Flagsmith[("Self-Hosted Flagsmith 2.295.0 + Postgres")]

    Engine <-->|"1. Inspect Env / Feature Versions v2 / Diff Revisions"| Flagsmith
    Engine -->|"2. Auto-synthesize boundary & deterministic canary identities"| Matrix["Matrix & Bucket Resolver"]
    Engine -->|"3. Run cold + warm-session Playwright journeys"| Browsers["Chromium Client Contexts (v1.9, v2.0, etc.)"]

    Browsers -->|"Standard Flagsmith SDK / App Traffic"| TargetApp["Demo Storefront App (or External App)"]
    TargetApp <-->|"Standard Flagsmith SDK api_url"| Proxy["FlagGuard Evaluation & Chaos Proxy"]
    Proxy <-->|"Upstream /api/v1/flags & /identities + Shadow Eval"| Flagsmith

    Engine -->|"4. On FAIL: Alert Health / Auto-Revert v2 Revision"| Flagsmith
    Engine -->|"5. Emit JSON, Traces, Contract Diffs, Remediation Rule"| Studio["Interactive Blast-Radius Studio + Static CI Report"]
```

---

## 4. Major Improvements & New Features to Build

### Feature 1: Drop-In Flagsmith Evaluation & Shadow Proxy
Replace the custom-only gateway contract (`/api/checkout-config`) as the primary integration path with a **standard Flagsmith SDK-compatible HTTP proxy** in FastAPI:
- **Supported Flagsmith SDK endpoints:**
  - `GET /api/v1/flags/` (forwards `X-Environment-Key`)
  - `GET /api/v1/identities/` & `POST /api/v1/identities/` (forwards `identifier`, `traits`, `transient`, and `X-Environment-Key`)
  - `GET /api/v1/environment-document/` (for server SDK local-evaluation mode, if requested)
- **What the proxy does automatically:**
  - Logs every evaluation event (`timestamp`, `environment_key`, `identity`, `traits`, `flag`, `enabled`, `value`, `reason`, `latency_ms`) into an in-memory/SQLite ring buffer exposed to the Studio UI.
  - **Shadow Comparison Mode:** Given a baseline environment/key and a candidate environment/key (or pinned Feature Versioning v2 revision), evaluates incoming live or replayed SDK requests against *both* and computes a real-time **JSON Schema & Type Compatibility Diff** (detecting removed keys, changed types, nested-object moves like `delivery_fee_cents -> delivery.fee_cents`, and disabled flags).
  - **Chaos / Mid-Session Switch Trigger:** Allows the rehearsal runner (or UI button) to switch the active revision mid-session (`N -> N+1`) cleanly between Step 1 (`quote`) and Step 2 (`order`), recording exact before/after payloads returned to the app.

> **Keep backward compatibility cleanly:** Keep `/builds/{name}/{asset}` serving for archived frontend builds (and update the demo storefront to talk to Flagsmith via the standard Flagsmith JS/Python SDK pointed at the FlagGuard proxy, rather than custom `X-Lab-Identity` headers).

---

### Feature 2: Flagsmith-Native Revision Diffing & Auto-Matrix Generation
Stop requiring users to manually write `expected_payload` for every test case in YAML when testing Flagsmith configurations:
- **Source Modes:**
  1. `--from-flagsmith` (primary): Connect to a Flagsmith project/environment with Feature Versioning v2 enabled, inspect the **Live revision vs Draft/Candidate revision** (or compare two environments, e.g., `production` vs `staging`), and extract all flags, segment rules, SemVer thresholds, and `PERCENTAGE_SPLIT` values.
  2. `--candidate <file.yml>` (CI / reproducible fixture mode): Retain existing YAML candidate workflow—and expand `models.py` beyond a single `SemVer >=` rule to support multiple flags, boolean toggles, multivariate variants, and standard Flagsmith segment operators (`EQUAL`, `GREATER_THAN_INCLUSIVE`, `LESS_THAN`, `REGEX`, `IN`, `IS_SET`, `PERCENTAGE_SPLIT`).
- **Auto-Generated Test Matrix:**
  - From any SemVer rule (e.g., `app_version >= 2.0.0`), automatically generate test vectors for **below threshold** (`1.9.0`, `1.9.9`), **exact boundary** (`2.0.0`), **above threshold** (`2.1.0`), and **missing trait** (`None`).
- **Deterministic Canary Bucket Resolver (Fixes WIP Flakiness Bug):**
  - When a segment includes `PERCENTAGE_SPLIT` (like `percentage: 25` in `demo/releases/reprice.yml`), **do not pass blind random UUIDs** for `canary` vs `holdback` cases.
  - Before starting Playwright for `canary` and `holdback` cohorts, probe Flagsmith's evaluation endpoint (with `transient=True`) across deterministic candidate IDs (`canary-probe-0`, `canary-probe-1`, ...) until one resolves with the canary segment match (`targeting_reason` / expected canary payload) and one resolves in holdback. Record the deterministic probe ID and exact `targeting_reason` in the report.

---

### Feature 3: Complete & Generalize Warm-Session Mid-Flight Rehearsal
Finish wiring and elevating the uncommitted WIP (`checkout.py`, `rehearsal_browser.py`, `demo/releases/*.yml`) into a first-class command/pipeline:
- **Upgraded Demo Storefront (Make the 2-minute demo visually unmistakable):**
  Upgrade the tiny 2-line demo HTML into a clean, realistic **Multi-Version Storefront Checkout App** (using real Flagsmith remote config + feature flags) supporting multiple client builds (`v1.9.0` legacy and `v2.0.0` current):
  - Shows cart items, promo banner / express shipping flag, delivery fee (`delivery_fee_cents` vs `delivery.fee_cents`), quote lock indicator (`quote_policy: hold` vs `reprice`), order summary, and live receipt panel.
  - Still deterministic, fast, self-contained, and zero-external-CDN so CI never flakes.
- **Browser & Transaction Invariants Checked Automatically:**
  1. **Cold Compatibility:** Legacy build (`v1.9.0`), current build (`v2.0.0`), and trait-omitted client all render valid pricing, have zero uncaught `pageerror` / `console.error` events, and keep primary CTAs functional.
  2. **Rollout Verification:** Current build (`v2.0.0`) actually receives the new config shape (catching `legacy-only` non-rollout regressions).
  3. **Warm-Session Invariant (Mid-Flight Revision Flip):**
     - Load page under Revision `N` (`baseline.yml`: `$4.99` fee, `Total $28.99`).
     - Trigger real Flagsmith Feature Versioning v2 publish to Revision `N+1` (`reprice.yml` or `honor-quote.yml`: 25% canary raises fee to `$7.99`).
     - Click **Place Order** on the *already-open browser document* (verify same `document_token`, zero page reloads).
     - **Catch silent bait-and-switch:** Fail loudly with screenshot + network diff if `charged_total_cents` (`$31.99`) diverges from `quoted_total_cents` (`$28.99`) under `quote_policy: reprice`, while passing when `quote_policy: hold` honors the active session quote!

---

### Feature 4: Closed-Loop Flagsmith Feedback (Feature Health / Auto-Rollback)
**Before implementing, inspect the running `flagsmith/flagsmith:2.295.0` OpenAPI schema/code in the local container** to confirm exact endpoints and OSS entitlements!
1. **Verify Feature Health availability in OSS `flagsmith:2.295.0`:**
   - Flagsmith's Feature Health integration uses a Project-level provider (`Project Settings -> Feature Health`) generating a webhook URL that accepts standard **Alertmanager payloads** with labels `flagsmith_feature` and `flagsmith_environment`.
   - **Test locally first:** Query the running Flagsmith API (`/api/v1/projects/{id}/...` or container Django code) to verify whether Feature Health provider creation and Alertmanager webhook ingestion work in the OSS image without an Enterprise license.
   - **If supported in OSS `2.295.0`:** Automatically register a `FlagGuard` Feature Health provider at bootstrap and POST a firing Alertmanager payload on `FAIL` (marking the flag **Unhealthy** right inside the Flagsmith UI) and a resolved payload on `PASS`!
   - **Fallback / Complementary OSS Action (Guaranteed to Work in `2.295.0`):** If Feature Health is license-gated in OSS `2.295.0`, implement **Automated v2 Revision Rollback & Flag Tagging**:
     - Tag the feature in Flagsmith (`flagguard:blocked` or `flagguard:verified`) and, on `--auto-rollback`, immediately republish the previous healthy Feature Versioning v2 revision (`POST /api/v1/environments/{env_id}/features/{feature_id}/versions/{prev_uuid}/publish/`), verifying readback so Flagsmith itself visibly reflects the blocked/reverted release!
2. **Use Official Versioned Flagsmith APIs Where Available:**
   - Audit `/api/__future__/environments/...` vs `/api/v1/environments/{env}/features/{feature}/versions/` (`POST` draft -> update state -> `POST .../publish/`) so v2 Feature Versioning works cleanly and predictably without undocumented side effects.

---

### Feature 5: Interactive "Blast-Radius Studio" Web UI + Polished Static Artifact
Replace the bare Jinja `<details>` page as the primary local/demo experience while **retaining self-contained static `index.html` + `report.json` output for CI**:
- Add a command `flagguard studio` (or `python -m client_compatibility_lab studio`) that starts a live local web UI (served by FastAPI, clean modern dark/light developer UI—zero heavy node build required if using clean vanilla/HTMX/Alpine or minimal prebuilt bundle, or lightweight Vite bundle checked in).
- **What the Studio displays live (tailored for the 2-minute demo video):**
  1. **Proxy Live Feed:** Real-time stream of Flagsmith evaluations (`identity`, `app_version`, matched segment, latency).
  2. **Contract & Schema Diff Panel:** Side-by-side JSON diff between Baseline/Live Revision and Candidate Revision, calling out breaking key mutations (`delivery_fee_cents` removed / moved to `delivery.fee_cents`).
  3. **Client Matrix & Warm-Session Split View:** Side-by-side browser screenshots (`v1.9.0` broken vs `v2.0.0` working; and Warm-Session `Quoted $28.99` vs `Charged $31.99` alert banner), network request/response inspector, and Playwright trace download.
  4. **Auto-Remediation Generator & One-Click Re-Test:** Suggests the exact Flagsmith segment fix (`app_version SemVer >= 2.0.0` + `quote_policy: hold`), lets the user apply it to Flagsmith (or export the exact YAML/CLI command), re-runs Playwright in place, and watches all red cards flip green!

---

### Feature 6: Clean Lifecycle, Automated Tests, and Real CI
- **Environment Cleanup / Recycling:** Add `--reuse-env` / automatic cleanup (`DELETE /api/v1/environments/{key}/` on teardown or `--keep-env` flag) so repeated runs do not clutter the local Flagsmith instance with dozens of stale `Candidate ...` environments.
- **Test Suite (`tests/`):** Add `pytest` unit and integration tests covering:
  - Manifest/candidate validation & multi-operator support.
  - JSON contract diffing & SemVer boundary matrix generation.
  - Deterministic canary bucket finder (`PERCENTAGE_SPLIT`).
  - Proxy forwarding & shadow-diff calculation (mocked + live local Flagsmith integration mark).
  - Full bad -> fixed -> legacy-only -> warm-session (`reprice` FAIL vs `honor-quote` PASS) end-to-end assertions.
- **GitHub Actions (`.github/workflows/compatibility.yml`):**
  - Trigger on `push`, `pull_request`, **and** `workflow_dispatch`.
  - Run `ruff` lint + `pytest` unit tests + full Docker Compose Flagsmith + Playwright compatibility & warm-session rehearsal matrix.
  - Fix doc directory typo (`docs/client compatability lab/` -> `docs/client-compatibility-lab/` or keep links updated) and update `README.md` with clear, verified setup & drop-in proxy instructions.

---

## 5. File-by-File Migration Plan (Keep vs. Refactor vs. Replace)

| Current File | Action | Target Role in FlagGuard |
| --- | --- | --- |
| `compose.yaml` | **Keep & Optional Enhance** | Keep `flagsmith:2.295.0` + `postgres:16`. Inspect whether `EXPERIMENTATION_ENABLED=true` adds value for experiment-flag validation without breaking fast CI startup. |
| `pyproject.toml` | **Extend** | Add `pytest`, `pytest-asyncio`, `ruff` (dev/test deps) and expose console script entrypoint `flagguard = "client_compatibility_lab.__main__:main"` (keep `python -m client_compatibility_lab` working too). |
| `client_compatibility_lab/models.py` | **Refactor & Expand** | Generalize `Rule` operators beyond `SemVer >=`; support multi-flag candidates, environment-diff sources, warm-session release specs (`RehearsalManifest`), and contract-diff schemas. |
| `client_compatibility_lab/flagsmith_lab.py` | **Refactor** | Clean up environment lifecycle (teardown/reuse), verify & standardize Feature Versioning v2 API calls (`create_draft` -> `publish`), add deterministic canary identity miner, add Feature Health webhook / auto-rollback + tagger. |
| `client_compatibility_lab/gateway.py` | **Refactor into `proxy.py` + `builds.py`** | Expose standard Flagsmith proxy endpoints (`/api/v1/flags/`, `/api/v1/identities/`, `/api/v1/environment-document/`) with telemetry capture & shadow comparison, while keeping static build archive serving. |
| `client_compatibility_lab/checkout.py` | **Finish & Integrate** | Wire into the rehearsal runner and upgrade to use the FlagGuard Flagsmith proxy + clean quote/order/receipt telemetry. |
| `client_compatibility_lab/runner.py` & `rehearsal_browser.py` | **Merge / Unify** | Unify cold matrix checks + warm-session mid-flight rehearsal under one clean orchestrator; add browser `console.error` / `pageerror` capture and JSON schema diffing. |
| `client_compatibility_lab/report.html` | **Upgrade + Add Studio UI** | Keep self-contained static `index.html` for CI artifacts (upgraded with JSON diff + warm-session timeline), and add interactive `studio` web UI for live proxy/rehearsal demos. |
| `client_compatibility_lab/__main__.py` | **Expand CLI** | Support subcommands: `run` (cold + warm-session suite), `rehearse` (or unified `--rehearsal`), `proxy` (standalone drop-in Flagsmith proxy), `studio` (interactive UI), `cleanup`. |
| `demo/client/*` & `demo/freeze_builds.py` | **Upgrade UI** | Upgrade `index.html` & `rehearsal.html` into a rich, legible storefront demo calling standard Flagsmith API paths through the proxy, and regenerate verified `.zip` builds & digests. |
| `.github/workflows/compatibility.yml` | **Upgrade** | Run on `push`/`pull_request`/`workflow_dispatch`, run `ruff` + `pytest`, run both cold and warm-session rehearsal gates, upload evidence, and verify SHA-256 promotion gate. |

---

## 6. Execution Plan (68 Hours to Submission — Nov 27 to Nov 29)

### Phase 1: Discovery & Core Plumbing (Friday Morning / Afternoon, Nov 27)
1. **Probe local `flagsmith/flagsmith:2.295.0` APIs first** (bring up `docker compose up -d --wait`):
   - Inspect exact Feature Versioning v2 endpoints (`POST /versions/`, `PUT` featurestates on draft, `POST .../publish/`) against the live container so we don't rely blindly on `/api/__future__/`.
   - Test whether Feature Health provider creation & Alertmanager webhook ingestion work in OSS `2.295.0` without an Enterprise license; lock in either Feature Health webhook or v2 auto-rollback + tagging based on observed response.
2. **Refactor `flagsmith_lab.py` & `models.py`:**
   - Implement environment cleanup/reuse (`cleanup`), multi-operator segment support, Flagsmith environment/version diff reader, and **deterministic `PERCENTAGE_SPLIT` canary identity resolver**.
3. **Wire `checkout.py` + `rehearsal_browser.py` end-to-end:**
   - Run `baseline -> honor-quote` (PASS) and `baseline -> reprice` (FAIL) against live local Flagsmith and verify `canary` vs `holdback` deterministically hit their intended segments 100% of the time.

### Phase 2: Drop-In Flagsmith Proxy & Upgraded Storefront (Friday Evening / Night, Nov 27)
1. **Build the Flagsmith SDK Proxy (`/api/v1/flags/`, `/api/v1/identities/`):**
   - Record evaluations, compute JSON Schema/Contract Diffs (baseline vs candidate), and capture SDK-to-UI causality.
2. **Upgrade the Storefront Demo (`v1.9.0` and `v2.0.0`):**
   - Make the storefront look like a real, polished checkout product (cart summary, promo/shipping flag badge, quote-lock banner, order receipt, clear inline diagnostics when a legacy client breaks or an order reprices).
   - Point the storefront at the FlagGuard proxy using standard Flagsmith payload paths so zero custom lab headers are needed in app code.
   - Regenerate builds with `demo/freeze_builds.py` and update SHA-256 digests.

### Phase 3: Blast-Radius Studio UI, Closed-Loop Flagsmith Gate & Tests (Saturday, Nov 28)
1. **Build the `studio` Web Dashboard + upgraded static CI `report.html`:**
   - Live evaluation stream, JSON contract diff view, side-by-side client screenshots, warm-session quote-vs-charged timeline, and one-click **"Apply Guardrail Fix to Flagsmith & Re-verify"** action.
2. **Implement Closed-Loop Feedback to Flagsmith:**
   - On compatibility or warm-session failure, automatically signal Flagsmith (Feature Health Unhealthy alert and/or automated v2 revision rollback + `flagguard:blocked` tag).
3. **Write `pytest` Suite & Polish CI:**
   - Add unit + integration tests (`tests/`) and update `.github/workflows/compatibility.yml` (`push`, `pull_request`, `workflow_dispatch`).
   - Run a clean-checkout verification from scratch on a fresh Docker volume to guarantee 100% reproducibility for judges.

### Phase 4: Demo Video, README & Submission Polish (Sunday Morning – 6:00 PM IST, Nov 29)
1. Rewrite `README.md` clearly around **FlagGuard** (1-command Docker + `uv` quickstart, drop-in proxy usage for any Flagsmith app, CI integration, and architecture diagram).
2. Capture screenshots and record a crisp **2:30 demo video** following the storyboard below.
3. Verify public GitHub repo, green + red GitHub Actions runs visible publicly, video playback/permissions, and submit before 6:00 PM IST.

---

## 7. Revised 2:30 Demo Video Storyboard (25% of Hackathon Score)

| Timestamp | Screen | What the Judge Sees & Hears |
| --- | --- | --- |
| **0:00–0:15** | Hook split-screen | *"Flagsmith lets teams ship remote config instantly—with HTTP 200. That means a valid JSON change can silently break cached `v1.9.0` clients OR reprice an active user's checkout mid-session. FlagGuard gates Flagsmith releases before customers pay for it."* |
| **0:15–0:45** | Live Storefront + FlagGuard Studio (Cold Break) | Point an existing app's Flagsmith URL at FlagGuard's drop-in proxy. Push a Flagsmith config change (`delivery.fee_cents`). Studio shows the live JSON contract diff, catches `v1.9.0` choking on missing `delivery_fee_cents`, and displays side-by-side browser evidence + Playwright trace. |
| **0:45–1:20** | Warm-Session Mid-Flight Rehearsal | Show a `v2.0.0` customer already viewing a `$28.99` quoted checkout. Trigger a Flagsmith Feature Versioning v2 25% canary rollout (`reprice.yml`) mid-session. User clicks **Place Order**—charged `$31.99`! FlagGuard catches the `Quoted != Charged` invariant violation in real time. |
| **1:20–1:50** | Flagsmith Dashboard (Closed Loop!) | Switch directly to the self-hosted Flagsmith UI: show FlagGuard automatically flagging the bad flag/revision (Feature Health Unhealthy / `flagguard:blocked` + auto-rollback to safe revision). Then apply the suggested SemVer `>= 2.0.0` + `quote_policy: hold` fix inside Flagsmith and watch Studio re-verify all cohorts green. |
| **1:50–2:15** | GitHub Actions CI Gate | Show a red CI run blocking `promotion` with downloadable screenshots/traces, followed by the green CI run verifying the exact candidate SHA-256 and unlocking promotion. |
| **2:15–2:30** | README + Drop-In Adoption | Show the 1-line `FLAGSMITH_API_URL` proxy integration and `uv run flagguard run` command—proving any Flagsmith team can self-host and adopt it in 2 minutes. |

---

## 8. Non-Negotiable Acceptance Checklist Before Final Submission

- [ ] **Zero dead/unwired code:** Every module in `client_compatibility_lab/` is wired into CLI/Studio and covered by tests (no orphaned `checkout.py` or `rehearsal_browser.py`).
- [ ] **Drop-in Flagsmith Proxy works:** Demo storefront (and external sample script) talks to standard `/api/v1/flags/` & `/api/v1/identities/` routes without bespoke gateway APIs.
- [ ] **Deterministic Canary Rehearsal:** `canary`, `holdback`, `legacy`, and `missing-version` cohorts deterministically hit their intended Flagsmith segments on 10/10 runs.
- [ ] **Closed-Loop Flagsmith Signal Verified:** Self-hosted Flagsmith dashboard visibly reflects pass/fail state (Feature Health or Revision v2 rollback + tags) in the video.
- [ ] **Environment Hygiene:** Repeated runs clean up or reuse test environments without leaving dozens of orphan environments.
- [ ] **Automated Tests + CI Passing:** `pytest` passes locally and `.github/workflows/compatibility.yml` shows real red (blocked) and green (promoted) runs on GitHub.
- [ ] **Clean-Checkout Replay:** Cloning fresh and following `README.md` works end-to-end with zero undocumented manual steps.
