# Leaderboard capsules

One file per result: the leaderboard form of a capsule, named `<id>.json`, as `coperceive repro leaderboard prepare` writes it. Do not edit a file by hand: its ids are hashes of its content, and the check refuses a changed file.

After adding or removing a file, run `coperceive repro leaderboard build site/leaderboard` and commit `site/leaderboard/board.json` with it. How to submit, what is checked and which of the project's own runs are listed: `docs/guides/leaderboard.md`.
