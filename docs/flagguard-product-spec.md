# FlagGuard product specification

FlagGuard helps teams test what a Flagsmith change will do to real application journeys before they release it. It runs journeys against representative client versions and customer groups, changes the flag while a journey is in progress, and records what the customer sees and what the application does.

The intended product is **CLI-first**. Developers can run it locally or as a release check in CI. It produces machine-readable results and portable evidence.

This document describes the complete intended product. The current repository implements a portion of it, as described in the status section.

## The problem

A feature flag can change application behavior without a new application release. That flexibility can expose problems that ordinary tests miss.

- An older app version receives a configuration value it cannot understand.
- A customer starts checkout under one configuration and finishes under another. The final charge differs from the price displayed.
- A change reaches a different customer group than intended.
- A rollback fixes new sessions while breaking sessions that began during the rollout.
- A flag evaluates successfully, but the application using its value still fails.

FlagGuard connects Flagsmith evaluations to observable application behavior. It helps a release owner assess a change for the journeys and client versions actually tested.

## Users and outcomes

| User | Desired outcome |
| --- | --- |
| Release engineer | Check a proposed Flagsmith change and receive a clear pass, fail, or execution error before promotion. |
| QA engineer | Run supported versions and customer journeys against a change and inspect evidence for failures. |
| Application developer | Reproduce a failing journey locally and verify a correction. |
| Team using self-hosted Flagsmith | Add a reusable release check to development and CI workflows. |

## Example

A shop changes its delivery fee from $4.99 to $7.99 for 25% of customers using app version 2.0.0 or later.

1. FlagGuard opens a checkout before the change. The customer sees **$28.99**.
2. It publishes the candidate change in a dedicated Flagsmith environment.
3. A fresh eligible checkout sees and pays **$31.99**.
4. The original checkout still displays **$28.99**. FlagGuard submits it and inspects the order receipt.
5. If the receipt charges **$31.99**, the run fails and records both amounts.
6. The team changes the candidate's quote policy from reprice to hold. The sandbox order service honors the original quote, and fresh eligible checkouts still receive the new price.
7. FlagGuard restores the baseline and checks an open checkout that received its quote before the restore.

The CLI provides the outcome, reason, and artifact paths. Screenshots, browser traces, request and response evidence, and a portable report help the team investigate.

## Complete product capabilities

### 1. Connect to Flagsmith and inspect a change

FlagGuard connects to a self-hosted Flagsmith instance and identifies the project, environment, flags, targeting rules, and values relevant to a rehearsal.

The intended product accepts the following sources for a proposed change.

- Two Flagsmith environments, such as staging and a dedicated rehearsal environment.
- Two accessible feature revisions, such as the current published revision and a candidate revision.
- A version-controlled candidate file for a reproducible local or CI run.

It displays changes relevant to the test, including enabled state, value, variant, segment rule, priority, and percentage allocation where supported. A structured diff identifies added or removed fields and changes in value or type. Whether a change breaks an application depends on the client and the journey assertions.

### 2. Generate representative test cases

FlagGuard reads supported targeting rules and prepares a test matrix covering relevant people and clients.

For an app-version rule at 2.0.0, useful cases include an older version, the exact boundary, a newer version, and a missing version trait. For a percentage rollout, FlagGuard finds identities that Flagsmith actually places inside and outside the rollout. It records the identity, traits, resolved value, and evaluation reason used for each case.

The complete product aims to support multiple flags, boolean and typed values, multivariate variants, and common targeting operators. Unsupported rules must be identified explicitly so a partial matrix cannot be mistaken for complete coverage.

### 3. Run application journeys

A team supplies a running application or an application startup command, plus a journey describing what to do and check. Journeys can cover checkout, booking, registration, subscription changes, and other workflows.

A journey has a preparation phase and a verification phase. For example, preparation opens a cart and records the quoted total. Verification submits the order and compares the receipt with that original quote. Teams can register supported client builds and versions so the same release is tested against each.

The current Python journey interface provides a starting point. The complete product should make the application connection, test data, actions, assertions, and results understandable and repeatable for another team.

### 4. Test fresh and already-open sessions

FlagGuard tests a customer who starts after the change and a customer who started before it. For an already-open session, it keeps the same browser context alive while Flagsmith publishes the candidate, then continues the journey.

Checks can include the value shown to the customer, the request sent by the app, the backend response, and the final visible result. The team defines the business invariant, such as the charged total matching the original quote.

FlagGuard records evidence that the session continued across the change and that the relevant candidate applied during the tested phase.

### 5. Rehearse recovery

A rehearsal can restore the baseline in the dedicated test environment after the candidate. FlagGuard verifies the restored flag state and revision history, then runs recovery checks.

A recovery case keeps a candidate-session journey open while the baseline is restored. It then verifies that an existing customer commitment remains consistent and that a fresh journey sees the restored behavior.

If the environment changes unexpectedly during the run, FlagGuard reports the conflict and avoids silently overwriting an unrelated revision. The report records whether recovery was attempted, completed, and verified.

### 6. Compare evaluations through a proxy

The existing-project command includes a local observer for the Python SDK's remote identity evaluations. An application points its SDK at FlagGuard, which forwards supported requests to Flagsmith and records the selected flag response.

A comparison mode could evaluate equivalent requests against baseline and candidate environments and show changes in resolved values. The comparison would retain the identity and traits needed to interpret the result and record which environment produced each response.

Support must be stated for specific SDKs, endpoints, and evaluation modes. Remote evaluation, local evaluation, caching, and real-time updates behave differently. An application may need configuration changes or instrumentation, and historical revision comparison requires a verified way to evaluate the intended revision. [Existing-project integration](flagguard-existing-projects.md)

### 7. Report impact and evidence

The CLI summarizes each tested case by client version, cohort, journey phase, and result. It shows failures with expected and observed values and links to evidence.

A complete run artifact should include:

- Candidate and baseline identifiers, input digests, flag revisions, and evaluation times.
- Selected test identities and traits, with relevant Flagsmith targeting reasons.
- Checks performed and their pass, fail, or error results.
- Screenshots and browser traces where available.
- Relevant application requests and responses, captured according to the journey.
- Recovery status and the final verified state of the dedicated environment.
- A machine-readable JSON report and a portable human-readable report.

Results describe the cases actually exercised. A small synthetic matrix does not measure the number of real customers affected.

### 8. Gate a release in CI

Teams can run FlagGuard locally and in CI using the same candidate and journey definitions. The CLI communicates a passing check, failed business assertion, and execution error through distinct exit codes.

CI retains evidence when a check fails. A dependent release step can verify the report and input digests before allowing a promotion. The current GitHub Actions workflow contains a dry-run promotion check for the bundled rehearsal. A real production promotion requires an integration specific to the team's release process.

### 9. Provide feedback and remediation

The full blueprint proposes reporting a failure back to Flagsmith and suggesting a correction. Examples include marking a flag unhealthy through a supported integration, tagging a flag, or exporting a suggested targeting or configuration change.

Feature Health availability, API behavior, licensing, and versioning and rollback endpoints must be verified for the target deployment. A suggestion should identify its evidence and assumptions. A change to a shared or production environment requires an explicit, reviewable operation and verification of the resulting state.

### 10. Manage the test environment lifecycle

FlagGuard should make repeated runs manageable. It should create isolated rehearsal environments, identify resources it owns, and support documented retention, reuse, or cleanup. Evidence must identify the environment and configuration used even when temporary resources are later removed.

Cleanup and reuse must handle failed and interrupted runs without removing unrelated Flagsmith resources or masking the result.

## CLI workflow

1. Configure a Flagsmith connection and select the baseline and candidate.
2. Register the application, supported client versions, and journeys.
3. Inspect the planned change and the cases FlagGuard intends to run.
4. Execute the rehearsal locally or in CI.
5. Read the case-by-case result and inspect failures.
6. Correct the application or candidate and rerun the journeys.
7. Use the passing evidence in the team's release process.

Existing command names and arguments are in the [README](../README.md). Future commands and file formats should be documented when implemented.

## Architecture

~~~mermaid
flowchart LR
    User["Developer or CI"] --> CLI["FlagGuard CLI"]
    CLI --> Input["Release and journey inputs"]
    CLI --> Coordinator["Rehearsal coordinator"]
    Coordinator --> Management["Flagsmith Management API"]
    Management --> Flagsmith["Self-hosted Flagsmith"]
    Coordinator --> Matrix["Case and identity selection"]
    Matrix --> Flagsmith
    Coordinator --> Browser["Browser journey runner"]
    Browser --> App["Application under test"]
    App --> SDK["Flagsmith SDK"]
    SDK --> Flagsmith
    SDK -. "Optional supported proxy" .-> Proxy["Evaluation and comparison proxy"]
    Proxy -.-> Flagsmith
    Coordinator --> Evidence["Reports and evidence"]
    Browser --> Evidence
    Evidence --> CI["CI release check"]
~~~

The coordinator prepares a test environment, selects cases, controls publication and recovery, and collects results. Flagsmith evaluates flags and targeting. The browser runner exercises the application and checks behavior. The optional proxy is a proposed integration path for supported SDK traffic.

## Technology direction

- **Python** for the CLI, orchestration, input validation, and Flagsmith integration.
- **Flagsmith** for flag values, targeting, and revision management in the selected deployment.
- **Playwright and Chromium** for browser journeys, screenshots, and traces.
- **FastAPI** for the example application and a future supported proxy service.
- **Docker Compose** for a repeatable self-hosted demo.
- **JSON and portable HTML** for evidence, with YAML or Python inputs where appropriate.
- **GitHub Actions** as an example CI integration.

## Current implementation

The repository currently contains:

- A self-hosted Flagsmith setup and a checkout rehearsal using two archived browser builds.
- Baseline, candidate, and rollback publication in a dedicated environment, with revision and state verification.
- Canary and holdback selection using the Flagsmith Python SDK, plus legacy and missing-version demo cases.
- A checkout-specific report with screenshots, browser traces, configuration evidence, and receipt comparisons.
- A journey CLI command that starts a separate app and runs trusted Python preparation and verification functions across a candidate publication.
- An existing-project command that clones a source environment, applies a selected flag's candidate-environment snapshot, observes Python SDK remote identity requests, and runs a declarative browser journey.
- An example external application and journey, a manual CI workflow with a dry-run gate, and checkout tests.

The custom journey command tests selected canary and holdback identities through baseline, candidate, and recovery phases. The application must use the provided Flagsmith connection and the identity and version intended by the journey. The journey is responsible for asserting its own application's behavior. See [CLI implementation](flagguard-cli-implementation.md) for the interface and limits.

Broader SDK proxy support, historical revision selection, multi-flag changes, generated test matrices, automatic Flagsmith health feedback, remediation, and environment lifecycle management remain product goals. The existing-project command tests one non-multivariate flag and one affected identity. The separate seeded rehearsal retains its semantic-version and percentage candidate format.

## Definition of a complete release

- A new team can configure a supported application and journey, run the CLI from the README, and understand the output.
- Supported Flagsmith inputs and targeting operators are documented and exercised against a real instance.
- Fresh, in-progress, and recovery journeys produce reproducible evidence for the tested client and identity matrix.
- Failed assertions, incomplete evidence, infrastructure failures, and recovery conflicts are distinguishable.
- CI retains evidence and can gate a real release step using the exact tested inputs.
- Optional proxy and Flagsmith feedback capabilities are documented for configurations verified to work.
- Tests cover representative failure paths, targeting boundaries, process interruption, revision drift, and environment cleanup.
- The demo shows the checkout failure, corrected run, and how another team can reproduce the workflow.

## Demo narrative

Open with the customer who sees $28.99 and is charged $31.99. Show the CLI run and captured quote and receipt, then point to the Flagsmith revision and canary rule that were active. Run the corrected candidate and show the same open checkout charged $28.99 while a fresh canary checkout pays $31.99. Finish with the rollback check and commands another developer can use.

The original broader proposal is preserved in [pivot.md](pivot.md). It includes an interactive studio concept. The current agreed implementation direction is CLI-first, with reports and evidence available for review.
