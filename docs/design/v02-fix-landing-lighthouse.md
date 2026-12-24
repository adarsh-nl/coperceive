# v0.2 fix: the landing Lighthouse gate must not depend on GitHub answering

Written on 2026-12-24 against `release/v0.2.0` at `fa6b7ca`.

## The problem

CI's landing job builds `site/` and runs `python scripts/site/run_lighthouse.py --enforce-gates site/dist`, which requires best-practices 100 on desktop and mobile. When the landing page loads, it asks `https://api.github.com/repos/adarsh-nl/coperceive/releases/latest` for the latest release (`site/src/download/releaseLoad.ts`, `refreshRelease`). The build asks the same URL once and embeds the answer (`site/vite.config.ts`, `__COPERCEIVE_RELEASE__`); the page asks again so that a release published after the build replaces the embed, and keeps one answer per tab in `sessionStorage`.

When GitHub refuses that request, Chrome logs `Failed to load resource: the server responded with a status of 403 ()`. Lighthouse's errors-in-console audit counts it, best-practices drops to 96 and the gate fails. The page itself handles the refusal correctly (it keeps the embed). So the gate's result depends on a remote service answering a shared CI runner. Whether the 403 is GitHub's limit for unauthenticated requests is unverified.

## Requirements for the fix

The gate audits the page as shipped, the Lighthouse run itself never depends on GitHub answering, and the gate is not weakened: no lower baseline, no skipped audit, no retry. The build's own request (`vite.config.ts`) is out of this fix's scope: it runs in the same CI job before Lighthouse and decides which of two panel states is audited (see "What a1 changes").

## Options

| Option | What it does | Verdict |
| --- | --- | --- |
| a1. Block the request in the Lighthouse run | `--blocked-url-patterns=<release URL>`, a flag of the pinned Lighthouse 13.5.0 that sends DevTools `Network.setBlockedURLs`. The request fails inside Chrome and never reaches the network. Chrome logs the blocked load as `net::ERR_BLOCKED_BY_CLIENT.Inspector`, which errors-in-console leaves out by default (its default `ignoredPatterns`). The page shows the embed, as it does for any visitor GitHub refuses. | **Chosen** |
| a2. Answer the request with a synthetic release | Run Lighthouse through its Node API with a puppeteer page that intercepts the request. Needs a Node driver script and a direct import of `puppeteer-core`, which is only a transitive dependency (making it direct would change `package.json` and the lock file). How Lighthouse's network recording behaves under puppeteer interception could not be checked here. A stand-in answer would also show made-up release data in the audited page. | Rejected: more code, an undeclared dependency, unverifiable here |
| a3. Point api.github.com at the local server | Chrome's `--host-resolver-rules` plus a local TLS server with a self-signed certificate that Chrome is told to trust. Needs certificate generation in the run and certificate-error flags whose effect on the best-practices audits is unknown. | Rejected: large and unverified |
| a4. Ignore the 403 line in errors-in-console | A custom Lighthouse config adding the release URL to the audit's `ignoredPatterns`. The request would still go to GitHub and the scores of other audits could still depend on its answer. | Rejected: weakens the audit |
| b. The page stops asking when an embed exists | A product change. The site is rebuilt on a push to `main` that touches `site/`, `docs/` or the Pages build files, by hand, and after every real release made by the release workflow (its `pages-rebuild` job dispatches the Pages workflow on `main` once the release is published). So visitors would lose the newer release only when a release is published by hand or outside that workflow, when the rebuild fails or lags behind the release, or when GitHub refuses the rebuild's own request and the embed is empty. It also does not fix CI: with an empty embed the page asks anyway, and the gate fails as before. | Rejected: a product change that does not remove the failure |
| c. Ask without a browser error | A failed load is logged by the browser whatever the script does. Asking only after a click would avoid it during the audit but changes the panel: visitors would not see their download until they click. | Rejected |

## What a1 changes

- `scripts/site/run_lighthouse.py` passes `--blocked-url-patterns` for the one release URL (`BLOCKED_URL_PATTERNS`); no audit, category or baseline changes.
- After each run it reads the report's `network-requests` table. A request to `https://api.github.com/` with a status code above 0 got an answer, so the run depended on GitHub: the gate fails and names the URL. A blocked request keeps Lighthouse's status code -1. A report without that table also fails the gate, since it cannot show that GitHub was not asked.
- It prints every error the errors-in-console audit counted, so a failed gate names the error in the CI log instead of only in the report artifact.
- The audited state is the embed, or "The latest release could not be read." when GitHub did not answer the build's request. Both are real visitor states; which one is audited still depends on GitHub answering the build, and whether both score at the gates is not measured. The measured failures came only from the run-time request (errors-in-console was the one failing audit). The success path with a live answer stays covered by the landing browser tests, which answer the request with a fixture (`_stub_latest_release`).

## Tests

- `tests/test_run_lighthouse.py` (no browser; a fake Lighthouse writes synthetic reports): the blocked URL equals the one in `releaseLoad.ts` and `vite.config.ts`; both runs pass exactly that block and no audit-changing flag; a synthetic console error still fails best-practices and is printed; any answered GitHub API request fails the gate; a report without the table fails it.
- `tests/test_landing_page.py::test_release_request_blocked_as_lighthouse_blocks_it_logs_no_counted_error` (CI's landing job, built site): launches the browser executable Lighthouse uses with Lighthouse's Chrome flags, sends it the same DevTools command, loads the shipped page and checks that GitHub never answers, the release request fails as blocked, no browser error remains once the blocked-load line is set aside, and a synthetic `console.error` is still counted.

## Risks

- Chrome's CDP marks the `urls` parameter of `Network.setBlockedURLs` deprecated in favour of `urlPatterns`. Lighthouse 13.5.0 still sends `urls`. If a later Chrome stops honouring it, the request reaches GitHub again and the new check fails the gate with the URL named, instead of failing at random.
- If a later Lighthouse drops `ERR_BLOCKED_BY_CLIENT.Inspector` from the default ignore list, best-practices fails on every run, visibly. Neither risk can make the gate pass wrongly.
- The browser test filters the blocked-load line itself; that a real Lighthouse run still counts any other error rests on its unchanged stock errors-in-console audit, read in the pinned source, not on a run here.
