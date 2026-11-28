# Client Compatibility Lab Execution Plan

The rollout rehearsal is now the submission demo. The milestones below describe the original payload compatibility prototype. [Current architecture](tech-stack.md#rollout-rehearsal) · [Current storyboard](demo.md)

Build one usable release check before polishing the report. The main milestone is three reproducible outcomes from real self-hosted Flagsmith and the same two client archives. The event closes **Sunday, November 29, 2026 at 8:00 PM IST**. The working target is to submit by **6:00 PM IST**. Each entrant registers, and the submission includes a public GitHub repository, setup README explaining the Flagsmith integration, and short demo video. [Official Toggle Wars rules](https://www.wemakedevs.org/hackathons/flagsmith/rules)

[Product idea](idea.md) · [Technical stack and architecture](tech-stack.md) · [Demo storyboard](demo.md)

## Deliverables

| Deliverable | Done when |
| --- | --- |
| Self-hosted setup | A clean Docker Compose stack can be bootstrapped and the expected flag can be resolved through the official Python SDK. |
| Versioned client fixtures | v1.9.0 and v2.0.0 are separate archives with verified digests. The two archives are reused across all three candidate runs. |
| Reusable Python runner | It reads `clients.yml`, seeds a versioned candidate, executes independent Playwright cases, retains evidence, and returns a meaningful exit code. |
| Compatibility report | HTML and JSON identify the candidate digest, client digests, observed app versions, received config, and outcomes. Failed rows open a screenshot and trace. |
| CI check | The bad candidate produces a real failed run and skips the dependent job. The fixed candidate passes and the dependent job verifies the exact candidate file. |
| Submission | An independent clean-checkout run succeeds, both CI outcomes are visible, and the two-minute recording is available. |

## First half day

### 1. Confirm the Flagsmith behavior

- Bring up a disposable local Flagsmith stack with Docker Compose. Pin the server and SDK versions used in the final demo after this test.
- Create a dedicated project and candidate environment. Enable one JSON config flag named `delivery_checkout_config`.
- Set the legacy default and the new value on a segment that matches `app_version SemVer >= 2.0.0`.
- Evaluate three fresh synthetic identities through the same Python SDK path the app will use. Confirm that `1.9.0` and missing version get legacy, and that `2.0.0` gets new. Boundary equality is part of the check.
- Apply the all-new default with the override absent. Confirm all three receive the new shape. Capture a small real response example for each shape so the browser runner and report can be developed in parallel. [Flagsmith Docker setup](https://docs.flagsmith.com/deployment-self-hosting/hosting-guides/docker) · [Flagsmith server SDK](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/server-side)

### 2. Establish browser proof

- Serve the two client builds, each with its own version constant, parser, and shared stable selectors for delivery fee and checkout.
- Point both builds at a thin FastAPI config endpoint. Return the JSON shape Flagsmith resolves and record the version trait the gateway used. Give each test case a fresh synthetic identity so a previous request cannot supply the missing trait.
- Run one Playwright case through each build. Capture its own config response from navigation and verify the fee, checkout state, and payload shape.
- Add the omitted-version case by removing only the version header from that case’s outgoing config request. Show the server-observed omission in the evidence. [Playwright network inspection](https://playwright.dev/python/docs/network) · [Flagsmith trait persistence](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/server-side#when-running-in-remote-evaluation-mode)

### 3. Make the go or no-go call

Give this **four to six hours** from the start of implementation. Proceed if the direct runs show the outcomes below with captured evidence from each browser. Manual Flagsmith setup is enough at this milestone. Start the runner and report work once the behavior is reproducible.

| Run | Required browser proof |
| --- | --- |
| Bad candidate | Two legacy cases fail and the new build passes. All three captured config requests receive HTTP 200 and the new shape. |
| Fixed candidate | All three cases pass. The legacy cases get legacy, and v2.0.0 gets new. |
| Legacy-only control | All three checkouts work. The v2.0.0 case fails the payload assertion because the new shape was never delivered. |

If the manual SDK probe works and the browser result is still wrong, inspect the exact request and response used by the page before automating setup. If the basic red-to-green browser sequence is still missing at the cutoff, review the cause and protect the remaining time for achieving a real demonstration.

## Implementation milestones

| When, IST | Work | Exit check |
| --- | --- | --- |
| **Thu Nov 26, first half day** | Prove real Flagsmith targeting and the three candidate runs. Agree on the config endpoint, manifest fields, and evidence shape. | The three runs match the expected case results above. Freeze the client archives and record their digests. |
| **Thu Nov 26, evening** | Implement candidate seeding, manifest loading, serial or bounded parallel browser runs, and JSON results. | One CLI invocation applies a candidate and emits complete results. A candidate or evaluation failure exits with an error and explains which step failed. |
| **Fri Nov 27** | Add the HTML report, traces, and CI with one candidate per run. Run the bad and fixed cases through the same workflow. | Failed run skips the dependent job. Successful run verifies the exact candidate digest. Both runs publish their evidence. |
| **Sat Nov 28** | Have someone run the README on a clean stack. Fix friction, take stable screenshots, and record the demo video with the real CI runs. | A clean-checkout replay works. The video shows the same client digests before and after the Flagsmith correction. |
| **Sun Nov 29** | Check public links, video access, Track 03 selection, and reproducibility. Submit by the internal 6:00 PM target. | The submission is visible and includes the public repo, README, and short demo. |

## Parallel work

With multiple builders or coding agents, assign independent work after agreeing on the endpoint shapes in [the technical plan](tech-stack.md). One person owns integration and verifies the real browser results.

| Workstream | Owns | Shared interface |
| --- | --- | --- |
| Flagsmith and gateway | Compose setup, bootstrap, candidate apply and readback, Python SDK path | Candidate file and `GET /api/checkout-config` |
| Checkout builds | Frozen v1.9.0 and v2.0.0 bundles, known failure copy, shared selectors | Version header, archived bundle digest, named browser selectors |
| Test runner | Manifest, Playwright contexts, observed payload assertions, machine-readable outcomes | Case definitions and `report.json` |
| Report and submission | Static report, screenshots and traces, CI artifact links, clean-checkout instructions, recording | `report.json` and the finished run artifacts |

The test runner and report can use sample result data while the gateway is being built. Release evidence comes from the integrated run against the actual stack.

## CI and verification

1. Start the disposable Compose stack and wait for the app and Flagsmith health checks. Bootstrap the test environment, then apply and read back the complete candidate settings.
2. Run the CLI with the chosen candidate. Save `report.json`, `index.html`, screenshots, and trace archives even when a case fails. Upload the versioned candidate file and its SHA-256 separately or alongside the report.
3. Run the dependent promotion check only on success. Download the same candidate bytes, calculate the file digest, and compare it with the digest emitted by the tested run. Label the job **Dry-run promotion** while it verifies the handoff. If a real demo promotion is implemented, apply the file only to the disposable release environment and verify the resulting settings.
4. Run the bad and fixed candidates as separate workflow runs so the judge can open an actual red result and an actual green result. Keep the legacy-only control available through the same CLI.

The archive digest produced by GitHub’s upload action identifies its artifact. The lab records and verifies a separate digest for the candidate file itself. [GitHub Actions job dependencies](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds) · [GitHub workflow artifacts](https://docs.github.com/en/actions/tutorials/store-and-share-data)

## Risks and scope decisions

| Risk | Planned response |
| --- | --- |
| Version trait leaks between cases | Use distinct synthetic identities for every case and repeat. Record the trait the gateway actually supplied. |
| Candidate differs from the one reported | Hash the full file, apply it to the isolated environment, and read back the flag, value, and targeting rule before running browsers. Stop on a mismatch. |
| A valid response hides an app failure | Require both received-payload checks and rendered behavior checks. Preserve screenshots of the visible failure. |
| Report or Actions polish runs late | Prioritize the CLI, real pass/fail runs, static evidence, and clean-checkout setup. The same local run can produce the video footage. |
| Setup is hard to replay | Pin dependencies, document bootstrap, and have a second person test the steps on Saturday. |

The MVP covers one checkout journey and two supported builds. Expansion is most valuable after the integrated demo. The first extension would register an additional archived build and journey using the same manifest and runner.
