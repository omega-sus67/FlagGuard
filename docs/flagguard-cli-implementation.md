# FlagGuard CLI implementation

The existing-project command provides a declarative journey and observes supported Python SDK requests. Its setup, run sequence, and limits are documented in [Rehearsing an existing Flagsmith flag](flagguard-existing-projects.md).

The custom journey command creates an isolated Flagsmith environment, publishes a baseline and candidate, and tests a separate app with a browser. It restores the baseline and verifies fresh and open journeys after rollback. The command is documented with a runnable example in the [README](../README.md).

## Journey interface

A trusted Python file exports two asynchronous functions.

- The preparation function accepts a Playwright page, the app URL and the selected identity. It opens the journey and returns any state required by verification.
- The verification function accepts the same page and that state. It raises an assertion error when the expected behavior fails.
- Either function can optionally accept keyword arguments named phase and cohort. Existing functions without those arguments continue to work. Cohort is canary or holdback. Phase is baseline, candidate_fresh, candidate_warm, before_rollback, rollback or rollback_warm.

FlagGuard starts the app command with a dedicated Flagsmith environment key and API URL. It also provides the selected canary identity and app version as environment variables. The journey receives the identity for each cohort and must arrange for the app to use that identity and version.

The standalone sample uses the Flagsmith SDK directly and its browser build declares version 2.0.0. Its startup rejects a different requested version. Its journey checks the identity and version in the app's quote response and the version in the order response.

## Run sequence

1. Create the environment and targeting segment, publish the baseline, and use the Flagsmith SDK to select canary and holdback identities.
2. Verify both live baseline evaluations and open one journey per cohort.
3. Publish the candidate and verify both live candidate evaluations. Run a fresh candidate journey and complete the original journey for each cohort. Open a further candidate journey for the rollback check.
4. Restore the baseline and verify the revision and flag state. Check fresh journeys and complete the journeys left open across rollback for both cohorts.
5. Write JSON, HTML, screenshots, browser traces and an app log. Exit 0 for a passing run, 1 for a failed assertion and 2 for an execution or recovery error.

FlagGuard checks that each retained browser document remains the same across the change. A journey may capture additional evidence, such as order requests and receipts, in its own assertions or browser trace. The independent SDK evaluation confirms Flagsmith's answer for the supplied identity, but does not by itself prove that a separate application used that answer.

## Limits

The candidate currently supports a single enabled flag, a default JSON object and one semantic-version plus percentage override. The app and journey are trusted local code. FlagGuard requires an app that can use the generated Flagsmith environment and identity. The environment and project segment remain for inspection after each run. Custom journeys cover the supplied version and two percentage cohorts, while the bundled checkout rehearsal also covers legacy and missing-version cases. CI provides a dry-run promotion gate.
