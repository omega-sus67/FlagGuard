# Rehearsing an existing Flagsmith flag

FlagGuard's existing-project integration runs a declarative browser journey against a local test application. It reads the selected flag from two Flagsmith environments, copies the baseline into a new rehearsal environment, and applies the candidate state there. The observer records the application's remote SDK identity evaluations as they pass through to Flagsmith.

## Prepare the application

Use an app instance with a test backend and synthetic data. The app command must read the following environment variables when it starts.

| Variable | Purpose |
| --- | --- |
| FLAGSMITH_ENVIRONMENT_KEY | SDK key for the cloned rehearsal environment. The default is a server key. Apps that pass the key to the browser use `--sdk-key-type client`. |
| FLAGSMITH_API_URL | Local FlagGuard observer URL, ending in /api/v1/. |
| FLAGGUARD_IDENTITY | The synthetic identity selected for this run. |
| FLAGGUARD_TRAITS | JSON object containing the journey's traits. |
| FLAGGUARD_APP_VERSION | Convenience value when the traits include app_version. |

The app's SDK needs to evaluate the chosen flag for the selected identity and traits during both preparation and verification. The checkout sample passes the identity through a browser header. For a test app that uses its normal login, pass a Playwright storage-state file with `--storage-state`. Each new browser context starts from that test session. [Authenticated HealthCheck example](flagguard-healthcheck.md)

The app process must be on the same host and be able to reach FlagGuard's loopback observer. The current integration starts the app using the command provided and waits for its URL to respond. A test app can use a path other than the root page.

## Connect to Flagsmith

For an existing Flagsmith installation, set FLAGGUARD_MANAGEMENT_API_KEY in the CLI process to an organisation management API key with permission to inspect the project, create and modify rehearsal environments, and create server-side SDK keys. This key stays in the orchestrator and is removed from the app's environment. It is not stored in the report.

The dedicated local Compose setup can also use its generated lab login. Project inspection lists the available environments and flags.

~~~bash
uv run --frozen flagguard inspect --project-id 1 --flagsmith-url http://127.0.0.1:8015
~~~

Choose the primary environment SDK keys for the baseline and candidate environments from the inspection output or Flagsmith dashboard. The selected flag must exist in their common project. Both environments are read by FlagGuard. The selected flag changes only in the clone.

~~~bash
uv run --frozen flagguard run-existing \
  --source-env SOURCE_SDK_KEY \
  --candidate-env CANDIDATE_SDK_KEY \
  --flag checkout_release_config \
  --scenario demo/external/journey.yml \
  --app-command 'uvicorn demo.external.app:app --host 127.0.0.1 --port 8101' \
  --app-url http://127.0.0.1:8101 \
  --flagsmith-url http://127.0.0.1:8015 \
  --out artifacts/existing-run
~~~

The sample app has a 2.0.0 client. For another app, replace the app command, URL, flag, scenario, and environment keys.

To see the working flow on the local demo stack without preparing the two environments manually, run the following commands after completing the README setup.

~~~bash
uv run --frozen python -m demo.run_existing --candidate reprice --out artifacts/existing-unsafe
uv run --frozen python -m demo.run_existing --candidate honor-quote --out artifacts/existing-corrected
~~~

The unsafe run exits 1. The corrected run exits 0. Open each output's index.html to inspect its results.

## Describe a journey

The sample file at [demo/external/journey.yml](../demo/external/journey.yml) describes a checkout.

~~~yaml
open: /builds/current/
traits:
  app_version: "2.0.0"
headers:
  X-Lab-Identity: "{{ identity }}"
before_change:
  wait: '#checkout-view[data-ready="true"]'
  remember:
    quoted_total: "#quote-total"
after_change:
  click: "#place-order"
  expect_contains:
    "#order-status": "Order placed · Charged {{ quoted_total }}"
~~~

- **open** is a path on the test app's origin. **baseline_open** optionally points to an equivalent, independently seeded fixture for the complete baseline control. By default the control opens **open** in a separate browser context. For actions that consume or change a shared record, provide a separate fixture.
- **after_change.wait_after_first_click** is a selector that appears when the first click has finished saving. Pass a trusted, read-only JSON-producing command with **--read-state-command** to record the application state immediately before that click and after this selector appears, before subsequent clicks. The command receives **FLAGGUARD_JOURNEY_PATH** for the current fixture. The report records its JSON output. Set **after_change.expected_state** to a JSON value to require that value after the first click, including in the baseline control.
- **identity** can be specified explicitly. If omitted, FlagGuard searches for a synthetic identity whose evaluation differs between the baseline and the candidate state projected into the clone.
- **traits** is a mapping of scalar values sent to Flagsmith by the app. It may be empty.
- **headers** optionally sets browser request headers. The identity template expands to the selected identity. It is an example of establishing the test identity, so replace it with the mechanism your test app uses.
- **before_change.wait** is a selector that becomes visible when the journey is ready.
- **before_change.remember** maps variable names to selectors whose text should be saved.
- **timeout_ms** sets the per-action and assertion timeout. It defaults to 5000 ms.
- **after_change.click** is a selector or an ordered list of selectors for actions that finish the journey.
- **after_change.expect** compares visible text exactly. **expect_contains** checks for a substring. At least one expectation is required. Values may reference the identity or a remembered value.

The current format covers one open, wait, remember, one or more clicks, and one or more text checks. Python journey hooks remain available through the separate journey command for custom flows.

## How a run works

1. Read the source and candidate flag snapshots and verify that both environments belong to the same project. Reject identical snapshots, multivariate flags, and differing flag dependencies.
2. Clone the source environment, verify the clone, and enable feature versioning in the clone. Other flags stay at the cloned baseline.
3. Select a synthetic identity and compare the expected baseline and candidate flag evaluations. Percentage assignment may differ between environments because Flagsmith can include the environment key in hashing. FlagGuard projects the selected flag into the clone's environment document, then verifies the expected evaluation against the live clone after publication.
4. Start the app with the clone's SDK key and the observer URL. Complete the entire baseline journey in a separate tab. A failed control blocks publication. Then open and remember a new baseline journey. The observer must see the app evaluate the flag with the selected identity and traits.
5. Publish the candidate flag snapshot into the clone. Run a fresh journey and complete the original open journey. Open another candidate journey for rollback.
6. Restore the original flag snapshot in the clone and verify its revision and state. Run a fresh journey and complete the journey opened before rollback.
7. Write a report, scenario and flag snapshots, screenshots, browser traces, and the app log. Exit 0 for pass, 1 for a failed assertion, and 2 for an execution, observation, or recovery error.

FlagGuard checks the selected flag's version and state before publication and recovery and checks relevant shared segment definitions during the run. It reports conflicts instead of intentionally overwriting an unexpected revision. The source and candidate environments are not modified by the rehearsal.

## Evidence and limits

The observer is verified with Python SDK 6.6.0 and HealthCheck's JavaScript SDK 4.1.0 using the remote POST identity evaluation endpoint. It also forwards GET flags requests. Passing journeys require matching POST identity evaluations containing the selected flag. The observer forwards the environment key, content type, accept, user agent, and standard Flagsmith application metadata headers. A missing request, wrong identity or traits, unexpected flag value, unsupported SDK endpoint, or cached result that produces no required request causes an execution error. The tested scope is remote evaluation with these two SDKs and the standard forwarded headers.

The report records the selected flag response, identity, traits, request time, and HTTP status. It does not store the server-side SDK key or request headers in those observation records. The browser trace, screenshots, app log, scenario, and flag snapshots may contain application data, so use test data and handle artifacts accordingly. The clone and its server-side SDK key remain active until the clone is removed in Flagsmith.

An observed response establishes what the SDK received. A journey's assertions establish the behavior the browser saw. The report does not independently prove that the app used that response internally.

Flagsmith's experimental flag-update endpoint supplies the snapshot read and write operations. It has deployment and workflow limitations. The clone does not reproduce identity-specific overrides, and the test uses a synthetic identity. The candidate changes the selected flag only, so differences in unrelated candidate flags are outside the rehearsal. The integration requires accessible environment documents, versioning support, and matching flag dependencies. The generated clone remains in Flagsmith for review and must be removed separately when no longer needed.

[Flagsmith experimental flag updates](https://docs.flagsmith.com/managing-flags/updating-flags) · [Flagsmith evaluation modes](https://docs.flagsmith.com/administration-and-security/billing-api-usage)
