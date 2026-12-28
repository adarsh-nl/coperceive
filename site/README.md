# Landing site

Static site in this directory. The build base is `/coperceive/`.

```bash
npm ci
npm run build
npm run preview
```

## Waitlist

The form posts `{ "email": "<address>" }` as JSON to the URL in
`VITE_WAITLIST_ENDPOINT`. Vite reads that variable at build time. Set it in the
environment that runs `npm run build`. Do not commit a real URL, and do not
name a hosted form service in source.

When `VITE_WAITLIST_ENDPOINT` is unset or blank, the form still renders. Submit
checks the address in the browser, sends no request, stores nothing, and shows
"Waitlist opens soon." A success line is shown only after the configured
endpoint responds with a success status.

## Leaderboard

`npm run build` also writes `dist/leaderboard/index.html` from `leaderboard/board.json`
and copies each capsule of `leaderboard/capsules/` beside it (`vite-leaderboard.ts`). The
build stops when an entry there (other than `README.md` and hidden ones) is not on the board
with the sha256 of its bytes, or a file the board lists is missing.
`leaderboard/maintainers.json`, when it is there, lists the capsules of the project's own
runs; their rows are marked, and the file itself is not published. `board.json` is
written by `coperceive repro leaderboard build site/leaderboard`, never by hand; see
`docs/guides/leaderboard.md`.

## Lighthouse gate

CI runs `python scripts/site/run_lighthouse.py --enforce-gates site/dist` after
`npm run build`. The page asks GitHub for the latest release when it loads; the
Lighthouse run blocks that one request inside Chrome, so the run itself never
depends on GitHub answering. The page is audited as a visitor sees it when GitHub
does not answer at run time: the release embedded at build time, or "The latest
release could not be read." when the build got no answer. The gate fails if any
request to GitHub's API gets an answer during the run, and the CI log lists
every browser error Lighthouse counted. Running it needs `npm ci` in `site/`
(for Lighthouse) and a Chromium.
