# Client Compatibility Lab Demo Storyboard

Open on two running checkout builds. Both received HTTP 200 from the config endpoint. The old app says **Delivery fee unavailable** and cannot check out. The new app shows **$4.99** and works. End with both builds working while the captured requests show that the old app received the legacy payload and the new app received the new payload. The build digests stay the same throughout.

[Product idea](idea.md) · [Execution plan](execution-plan.md) · [Technical stack and architecture](tech-stack.md)

## What the video must prove

1. **User consequence.** The old version visibly fails a real browser checkout check when given the new config.
2. **Flagsmith causality.** The exact payloads the browsers received change after the Flagsmith default and version-targeted override change.
3. **Release consequence.** The bad candidate fails CI and the dependent promotion check is skipped. The corrected candidate passes and the same file digest reaches the dependent job.
4. **Successful rollout.** After the fix, v2.0.0 still receives the new shape. The legacy default is only for clients outside the version segment.
5. **Reuse.** A new team can register its own archives and run the documented CLI against a candidate.

## Two-minute recording

| Time | Screen | Narration and evidence |
| --- | --- | --- |
| **0:00–0:12** | Split screen with both actual checkout builds and captured HTTP statuses | “Both clients got HTTP 200. The current release still checks out. The previous release is stuck.” Point to the disabled button and version labels. |
| **0:12–0:35** | Bad-candidate report with the old build’s red row expanded | Show the screenshot, `delivery.fee_cents` in the consumed payload, and the failed fee and button assertions. Then show the red CI check and skipped **Dry-run promotion** job. |
| **0:35–0:58** | Self-hosted Flagsmith dashboard | Show the bad default and the corrected routing. The default serves `delivery_fee_cents`, and the segment for `app_version SemVer >= 2.0.0` serves the new nested shape. The corrected CI run is seeded from the matching versioned candidate file. |
| **0:58–1:30** | Corrected run with old and new checkout previews and both payload panels open | “Both checkouts now work. The two builds received different payloads by design.” Show matching build digests between the two runs. Expand the omitted-version row and point to the observed missing trait and legacy fallback. |
| **1:30–1:48** | Green GitHub Actions run and candidate digest in the lab report | Show the dependent job successfully verifying the tested candidate file. A verification-only job stays labeled **Dry-run promotion**. |
| **1:48–2:00** | Short `clients.yml` and README reproduction command | “Register the versions you still support, then run the candidate against the same checkout journey before publishing.” |

The organizer recommends two or three minutes with most of the video devoted to the working project. The video is 25% of the published scorecard according to the organizer’s guide. [How to Win Toggle Wars](https://www.wemakedevs.org/blogs/how-to-win-toggle-wars)

## Evidence to prepare before recording

- **Bad and fixed run links.** Open both CI runs before recording. Make the actual red result, skipped dependent job, and green rerun easy to find.
- **Matching build identifiers.** Show human-readable versions on the page and shortened archive digests in the report. Keep full digests visible in the detail view.
- **Actual browser captures.** Collect the response body, screenshot, and trace from the page’s own request. Use the same synthetic basket and fee in every run.
- **Candidate proof.** Record the complete candidate digest in the report and verify it in the downstream job. If showing an edit in the Flagsmith dashboard, ensure the corrected fixture used for the recorded run matches the settings on screen.
- **Control run.** Keep the legacy-only result available for the README or an extra clip. It shows all checkouts working while the v2.0.0 payload assertion catches the missing rollout.
- **Readable framing.** Zoom the report so versions, button states, the fee, key JSON fields, and verdicts can be read at normal playback size. Keep setup and long trace output out of the opening.

## Report layout for the recording

1. Show the **candidate name, result, and short digest** at the top.
2. Put the **two checkout screenshots side by side** with version and result labels.
3. Use one table row per case for declared version, observed version, payload shape, displayed fee, checkout state, and verdict.
4. Give each failed row an expandable panel with the exact payload, assertion, screenshot, and trace link. Allow passed rows to open the same evidence so the final shot can show both successful payloads side by side.

The finished demo should be understandable without reading the repo. The README and downloadable artifacts let a judge replay the same results afterward.
