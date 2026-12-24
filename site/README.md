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
with the sha256 of its bytes, or a file the board lists is missing. `board.json` is
written by `coperceive repro leaderboard build site/leaderboard`, never by hand; see
`docs/guides/leaderboard.md`.
