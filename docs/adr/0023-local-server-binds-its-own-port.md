# ADR 0023 — The local server binds its own port and reports it

Status: accepted (PM decision, 2026-12-08). Supersedes two lines of [ADR 0014](0014-desktop-app.md) section 4, "Execution Target A: Local": the "Port Allocation" line, and the `--port <port>` argument in the "Sidecar Process" line. The rest of ADR 0014 stands. ADR 0014 itself is not edited: no ADR in this repository carries a "Superseded by" line, and [ADR 0022](0022-drop-macos-intel.md) supersedes a note in ADR 0018 the same way, in its own text only.

## Context

ADR 0014 section 4 had the desktop app find a free loopback port itself: bind port `0` in Rust, read the port, close the socket, then start `coperceive serve --port <port>`. Between the close and the server's own bind, any other process on the machine can take that port. Two things can then go wrong:

- The server cannot bind and the local session fails to start.
- Another process is listening on the port. The app polls `/api/health` there and sends the session's bearer token to it.

The gap is real: the unit test of the pick step failed intermittently in CI with "address in use".

The folder for the token and the log was `coperceive-local-<app pid>` in the temp folder. The name is predictable, and the app accepted a folder that already existed. On a shared `/tmp`, another local user could create it first (finding FOLD-07 in the [security review of 2026-11](../security/review-2026-11.md)).

The cluster job has always worked the other way round: the job picks its port on the compute node and writes it to an owner-only file that the app reads (ADR 0014 section 5).

## Decision

1. **The server binds, the app reads.** The app starts `coperceive serve --host 127.0.0.1 --port 0 --port-file <path> --token-file <path> --root <folder>`. With `--port-file`, the server binds and listens on its own socket, writes `port=<n>` to a new owner-only file in the same folder, renames that file into place, and then serves on the same socket. The socket is never closed between the report and the first request.
2. **The app learns the port only from that file.** Starting the server no longer returns a port. One deadline (60 s, as before) covers the wait for the report and the health poll together.
3. **One private folder for each server.** `coperceive-local-<app pid>-<16 random hex digits>` in the temp folder, created new (creation fails if the name exists). On Unix it has mode `0700`. On Windows its ACL is set to the current user only, and the start fails if that cannot be done. It holds `token-<id>.txt`, `serve-<id>.log` and `port-<id>.txt`; no file name contains the port.
4. **The report is read with care.**
   - The folder must be a real folder, not a link, and private to the current user: owner and mode on Unix, the ACL check on Windows.
   - The report must be a regular file. It is opened without following a link on every OS. On Unix it must belong to the current user and have no permission bit for group or others.
   - The content must be exactly `port=<n>` and a newline, with `n` from 1 to 65535. Anything else is an error, not a guess.
5. **The pick step is removed** from the app (`src-tauri/src/port.rs`).

## Why a file and not the first line of the server's output

The server's output is its log: it carries the access lines that the smoke tests read. Reading the port from a pipe would need a thread in the app that drains the pipe for the whole life of the server, and a drain that stalls would block the server. A file needs no change to how the output is wired, and it is the mechanism the cluster job already uses.

## Consequences

- The gap between picking and binding is gone for every local server the app starts: a local folder, a switch to another folder, and a cluster dataset read over SSH.
- The token goes only to the port that was reported from inside the private folder.
- `coperceive serve` run by hand is unchanged: it binds the port it is given, and nothing is written without `--port-file`.
- Not covered: a process of the same user, which can read the token file as well. The same pick-then-bind pattern remains in the cluster job script and in three helper scripts; that is separate work.
- The Windows ACL check reads the output of `icacls` and looks for three group names in English. On a Windows with other display names it would not see those groups.
