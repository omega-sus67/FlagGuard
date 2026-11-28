# Demo storyboard

Open on two orders from the same 2.0.0 checkout build. The fresh canary order shows **$31.99** and pays **$31.99**. The checkout that was already open shows **$28.99** and also pays **$31.99**. The release is a 25% Flagsmith canary for clients on version 2.0.0 or later.

## Two-minute recording

| Time | Screen | Narration and evidence |
| --- | --- | --- |
| 0:00–0:15 | Unsafe report with the first two amount cards on screen | “These orders used the same client. This one was open before the config changed. The customer saw $28.99 and the order charged $31.99.” |
| 0:15–0:38 | Open the matching browser evidence panel | Point to the original quote ID in the order request and the charged total in the server receipt. Show the screenshot with both amounts on screen. |
| 0:38–1:00 | Flagsmith dashboard and revision timeline | Show the segment rule, the version time and IDs, and the rollback revision. The same synthetic canary identity runs on v1.9.0 and without a version trait, and Flagsmith serves the default to both. |
| 1:00–1:30 | Corrected report with fresh and open checkout amounts | “Keep the same price increase. Honor quotes already issued.” Show the single change from `quote_policy: reprice` to `quote_policy: hold`. Fresh canary checkout pays $31.99. The original quote pays $28.99. |
| 1:30–1:50 | Rollback evidence | A fresh checkout returns to $28.99. A canary checkout quoted $31.99 before rollback still pays its original quote. |
| 1:50–2:00 | README and GitHub Actions workflow | Show the two reproduction commands and the CI evidence artifact. If recording a hosted workflow run, show the dry-run gate accepting the corrected release and the failed-run evidence from the unsafe one. |

## Prepare the recording

- Run both candidates from the README. Keep the HTML reports, Chromium traces, and corresponding Flagsmith environments open.
- Sign in to the local Flagsmith dashboard using the generated lab password. Show the scope of the canary and the version history. The live flag value is back at baseline after the rehearsal.
- Expand the unsafe open checkout in the first report and its counterpart in the corrected report. Keep the viewport zoom high enough to read the two prices.
- Use the holdback and legacy rows to explain who stayed on the default when the candidate was live. The phase evidence retains targeting reasons and app version traits for both the quote and the order.

[Reproduction commands](../../README.md) · [Product idea](idea.md) · [Organizer demo guide](https://www.wemakedevs.org/blogs/how-to-win-toggle-wars)
