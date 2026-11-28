# Client Compatibility Lab

**Toggle Wars submission · Track 03 · Build on Open Source Flagsmith**

**Primary user:** Release engineers and QA teams supporting multiple shipped client versions

Client Compatibility Lab checks what a Flagsmith release does to customers who are already in a workflow when the config changes. It opens archived client builds, publishes a versioned canary, submits the original quotes, and verifies what the order service actually charges. It also exercises rollback with checkouts that span that second change.

[Execution plan](execution-plan.md) · [Technical stack and architecture](tech-stack.md) · [Demo storyboard](demo.md)

## Rollout rehearsal

A delivery fee increases from $4.99 to $7.99 for 25% of identities on client version 2.0.0 or later. A fresh canary sees a $31.99 checkout total. A checkout opened before the candidate still displays the $28.99 quote. Under the unsafe candidate, the order service reads the latest Flagsmith config and charges that open checkout $31.99. The corrected candidate holds the original quote, and new canary orders still pay $31.99.

Flagsmith resolves the segment, returns the targeting reason, and records the baseline, candidate, and rollback revisions. The browser evidence records the displayed price, the quote sent to the order service, and the actual sandbox receipt. During rollback a fresh checkout returns to $28.99, while a canary quote opened before rollback retains its $31.99 price. [Reproduction and architecture](../../README.md)

## The release problem

A mobile, desktop, or web team can change remote config independently of the client release cycle. A candidate may be valid JSON and arrive with HTTP 200, while an older client still expects a field that has moved. Teams that validate a config change against their latest build can approve a release that leaves older installs unable to finish a task. Flagsmith Remote Config uses the same targeting rules as feature flags, including segment overrides based on app-version traits. [Flagsmith Remote Config](https://docs.flagsmith.com/managing-flags/core-management#remote-config) · [Flagsmith segment rule operators](https://docs.flagsmith.com/flagsmith-concepts/segments/segment-rule-operators)

### Who would use it

| User | Release decision |
| --- | --- |
| Mobile release engineer | Can we enable a new payload while older app-store versions are still in use? |
| Desktop or web platform team | Can installations or cached clients on the previous build still complete checkout after the config changes? |
| Partner integration owner | Can a client pinned to an older contract still read its settings and complete its critical workflow? |

The hackathon build uses two separately versioned browser clients. It establishes the result for the registered builds, candidate, and journey in the report. Native and partner use cases describe where the product could extend.

## Original payload compatibility check

The demo changes the shape of a **delivery fee** while preserving its value of 499 cents. Both clients load the payload from the same FastAPI endpoint backed by real self-hosted Flagsmith.

| Config format | Payload | Client support |
| --- | --- | --- |
| Legacy | `{"delivery_fee_cents":499}` | Both builds |
| New | `{"delivery":{"fee_cents":499}}` | Version 2.0.0 |

Version **1.9.0** requires the legacy field. If it is missing, the page displays **Delivery fee unavailable** and disables checkout. Version **2.0.0** supports both shapes during the transition. A third test runs the same 1.9.0 build with its version header omitted to exercise the environment default. All three use a synthetic basket.

| Candidate | v1.9.0 | v2.0.0 | v1.9.0 with version omitted |
| --- | --- | --- | --- |
| **Bad** — new payload is the default | New payload, checkout disabled | New payload, checkout works | New payload, checkout disabled |
| **Fixed** — legacy default, new payload for `app_version SemVer >= 2.0.0` | Legacy payload, checkout works | New payload, checkout works | Legacy payload, checkout works |
| **Legacy-only control** — legacy payload is the default for everyone | Legacy payload, checkout works | Legacy payload, checkout works, rollout check fails | Legacy payload, checkout works |

Every case expects to render **$4.99** and enable checkout. Each case also expects its intended payload shape. The v2.0.0 case must receive the new shape even though it can render both. This makes the successful run evidence of compatibility **and** a successful rollout for the intended new build.

## Release owner workflow

1. Register the supported client archives and their smoke checks in `clients.yml`.
2. Describe the release candidate in one file containing the flag’s default value and complete override rule, if present.
3. Run the Python CLI locally or in CI. It verifies the client artifacts, applies the candidate to a test Flagsmith environment, and runs the browser checks.
4. Open the generated HTML report. A failed row shows the actual screenshot, the config returned to that browser, and the assertion that failed.
5. Correct the rule in Flagsmith, record the corrected candidate, and rerun the same builds. Use the report and candidate digest in release review.

## Why it belongs in Track 03

The lab uses Flagsmith to decide what configuration each client actually receives. The reusable parts are the build manifest, runner, candidate file, and report. A team can point the runner at another trusted client archive and smoke check while using the same release workflow. That maps directly to Track 03’s emphasis on self-hosted Flagsmith, developer tooling, integrations, and reuse. [Toggle Wars scorecard](https://www.wemakedevs.org/hackathons/flagsmith#judging)

Playwright already runs browser journeys and captures traces. Pact already provides a matrix of tested consumer and provider versions. Unleash Playground already compares flag outcomes across environments. The Lab’s contribution is bringing **a versioned Flagsmith config candidate, actual shipped builds, and browser evidence** into one release check a team can repeat. [Playwright trace viewer](https://playwright.dev/python/docs/trace-viewer) · [Pact Can I Deploy](https://docs.pact.io/pact_broker/can_i_deploy) · [Unleash Playground](https://docs.getunleash.io/concepts/playground)
