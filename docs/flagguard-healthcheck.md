# FlagGuard on EddieHub HealthCheck

HealthCheck scores open-source repositories. It uses Flagsmith to decide which checks a user can hide in repository settings. The demo runs the archived, MIT-licensed app at commit `c92d0141ff1290dfaa326099281ef6bebbd9e736`. Both release candidates are local test configurations. [HealthCheck source](https://github.com/EddieHubCommunity/HealthCheck/tree/c92d0141ff1290dfaa326099281ef6bebbd9e736) · [MIT license](https://github.com/EddieHubCommunity/HealthCheck/blob/c92d0141ff1290dfaa326099281ef6bebbd9e736/LICENSE)

## What the release changes

A reviewer has already opted out of **Default Branch**. The next release adds **Branches** to the list of optional checks. In the unsafe version, the flag value also drops **Default Branch**. HealthCheck builds the form from that value and replaces the saved list with the submitted checkboxes. Once the checkbox disappears, clicking **Save** can erase the existing opt-out. Rollback restores the flag value. A tab opened on the unsafe release can still submit the form it already had and erase the preference after rollback. [Flag defaults](https://github.com/EddieHubCommunity/HealthCheck/blob/c92d0141ff1290dfaa326099281ef6bebbd9e736/src/config/flagsmith.json) · [Settings form](https://github.com/EddieHubCommunity/HealthCheck/blob/c92d0141ff1290dfaa326099281ef6bebbd9e736/src/app/account/repo/settings/%5Bid%5D/form.js) · [Save action](https://github.com/EddieHubCommunity/HealthCheck/blob/c92d0141ff1290dfaa326099281ef6bebbd9e736/src/app/account/repo/settings/%5Bid%5D/action.js)

| Flag value | Optional checks |
| --- | --- |
| Baseline | Activity, Default Branch |
| Unsafe | Activity, Branches |
| Corrected | Activity, Branches, Default Branch |

## Run it again

After the [FlagGuard setup](../README.md#run-locally), install Node.js 24 with npm. The demo uses GitHub and npm to fetch the pinned app and its dependencies, and uses Docker to run its temporary database alongside the Flagsmith stack. It requires no GitHub login.

```bash
uv run --frozen python -m demo.healthcheck.run --out artifacts/healthcheck
```

Open `unsafe/index.html` and `corrected/index.html` in the output directory for screenshots and the observed SDK responses. `summary.json` includes the database reads around the baseline control Save and the stale-tab Save, along with each candidate's exit code. The combined command succeeds when both controls behave as expected.

Run an individual candidate to use its release status as a gate. The unsafe candidate exits `1`, the corrected candidate exits `0`, and an execution error or unexpected demo result exits `2`. The [GitHub Actions workflow](../.github/workflows/compatibility.yml) exposes both candidates and requires a passing rehearsal before its dry-run promotion check.

```bash
uv run --frozen python -m demo.healthcheck.run \
  --candidate unsafe --out artifacts/healthcheck-unsafe
uv run --frozen python -m demo.healthcheck.run \
  --candidate corrected --out artifacts/healthcheck-corrected
```

## Integration with the app

The helper fetches HealthCheck into a temporary checkout and adds one SDK setting so its existing JavaScript SDK accepts the loopback `FLAGSMITH_API_URL`. The launch command uses the rehearsal environment's client SDK key because HealthCheck serializes the SDK state for the browser. The normal settings page and save action run against the app's migrations in a temporary PostgreSQL database. A synthetic test user and a NextAuth database session let Playwright sign in without external credentials. [HealthCheck SDK initialization](https://github.com/EddieHubCommunity/HealthCheck/blob/c92d0141ff1290dfaa326099281ef6bebbd9e736/src/config/flagsmith.js) · [Demo runner](../demo/healthcheck/run.py)

FlagGuard uses the same [`run-existing`](flagguard-existing-projects.md) command and [declarative YAML](../demo/healthcheck/journey.yml) available to other projects. Its observer forwards the app's identity evaluation to Flagsmith and records the `optionalchecks` response. The browser saves the form, returns to settings, and verifies that **Default Branch** remains checked. FlagGuard runs the journey in fresh sessions and in tabs held open across both publishing and rollback. The demo reads PostgreSQL independently to show the effect on stored state. The upstream repo is archived. The integration and both flag changes run locally.

## Demo video sequence

1. Open the unsafe report's `baseline` screenshot and show the checked **Default Branch** box. Explain the user's existing opt-out.
2. Show the flag diff. Both candidates add **Branches**. The unsafe value drops **Default Branch** from the form.
3. Open `candidate_fresh` in the unsafe report. Show the screenshot from the real settings page, the failed assertion, and the JavaScript SDK response with the changed list. Point to the failed release status.
4. Show `rollback_warm`. The SDK observed the restored flag, but a tab opened under the unsafe flag still submitted a form without **Default Branch**. Show `stale_tab_save.before` and `stale_tab_save.after` beside the rollback revision. Both measurements belong to this specific Save.
5. Switch to the corrected report. Show **Branches** alongside the checked **Default Branch** option, the passing baseline control and six release phases, and the unchanged PostgreSQL row.
