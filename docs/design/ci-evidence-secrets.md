# CI Evidence Allow-List and Secret Scanner (F3)

Proposed on 2026-12-22 for v0.1.4 (F3). Audited on `release/v0.1.4` at `fb530b8803bc17021e990875daba4f6bfaba794a`.

## Problem

A failing Windows smoke run's evidence artifact previously included the local server's token file (2026-12-05). Workflow artifacts on a public repository are downloadable, so every evidence upload must be constrained by an explicit allow-list and scanned before upload so no secret, key, token, or oversized file can ever be uploaded.

## Audit of every `actions/upload-artifact` in `.github/workflows/ci.yml`, `viewer-bench.yml`, and `release.yml`

- **`.github/workflows/viewer-bench.yml:82`** (`bench`, `if: always()`, `viewer-bench-${{ runner.os }}`): uploads `viewer-bench.json`, `viewer-bench.table`, `viewer-bench.stdout`. Covered by F3 staging + scanner.
- **`.github/workflows/release.yml:178, 329, 468, 561`**: build-asset uploads (installers, updater tarballs, and legitimate `.sig` signature files). Intentionally left untouched by the evidence scanner because `.sig` is in the evidence deny-list.

| # | `ci.yml` line | Job | Artifact name | Current `path:` | `if:` | Can include secrets? |
|---|---|---|---|---|---|---|
| 1 | `:276` | `e2e` | `viewer-screenshots` | `/tmp/e2e-shots` | `always()` | Low (PNGs, but whole dir uploaded) |
| 2 | `:282` | `e2e` | `viewer-media` | `docs/media/Town03-000.png`, `Town03-000-split.png`, `hero_recording.mp4` | default (success) | No (committed/generated synthetic media) |
| 3 | `:329` | `landing` | `landing-page-media` | `/tmp/landing-artifacts/*.png`, `hero_recording.webm` | `always()` | No (public site screenshots/video) |
| 4 | `:581` | `desktop-linux` | `coperceive-desktop-linux-deb` | `${{ env.DEB_FILE }}` | default | Build artifact (not evidence; out of scope for evidence allow-list, but still scanned/separated) |
| 5 | `:586` | `desktop-linux` | `coperceive-desktop-linux-appimage` | `${{ env.APPIMAGE_FILE }}` | default | Build artifact |
| 6 | `:593` | `desktop-linux` | `desktop-linux-screenshots` | `/tmp/e2e-shots/*.png` | `always()` | Low (PNGs) |
| 7 | `:772` | `desktop-windows` | `desktop-windows-smoke-evidence` | `${{ runner.temp }}/windows-smoke-evidence` | `always()` | **HIGH** — collected by `windows_smoke_evidence.ps1` from app/smoke temp dirs (could include `token-*.txt`, `marker`, `servers.json`, `state.json`, logs with bearer headers) |
| 8 | `:788` | `desktop-windows` | `coperceive-desktop-windows-x86_64` | `${{ env.INSTALLER_PATH }}` | default | Build artifact |
| 9 | `:795` | `desktop-windows` | `desktop-windows-screenshots` | `${{ runner.temp }}/e2e-shots/*.png` | `always()` | Low (PNGs) |
| 10 | `:992` | `desktop-macos` | `coperceive-desktop-macos-arm64` | `${{ env.DMG_PATH }}` | default | Build artifact |
| 11 | `:997` | `desktop-macos` | `desktop-e2e-screenshots` | `/tmp/e2e-shots/*.png` | `always()` | Low (PNGs) |

### Evidence-producing scripts
- `scripts/desktop/windows_smoke_evidence.ps1` (`Write-SmokeEvidence`, `Add-SmokeEvidenceNote`, `Get-SmokeEvidenceDir`): writes text logs into `$RUNNER_TEMP/windows-smoke-evidence`.
- `scripts/desktop/smoke_test_windows.ps1`: captures screenshots into `$RUNNER_TEMP/e2e-shots`.
- `scripts/desktop/smoke_test_linux.sh`: captures screenshots into `/tmp/e2e-shots`.
- `scripts/desktop/smoke_test.sh`: captures screenshots into `/tmp/e2e-shots`; optionally preserves redacted logs if `COPERCEIVE_PRESERVE_LOGS_DIR` is set.
- `scripts/desktop/e2e_desktop.py`: captures screenshots into `/tmp/e2e-shots`; deferred L4 failure dump of app-instance logs will be routed exclusively through the allow-list and scanner.

## Design

1. **Allow-list (`scripts/ci/evidence_allowlist.json`):**
   - One reviewed JSON file listing allowed evidence filenames/globs and extensions per artifact (`*.png`, `*.webm`, `*.mp4`, `deadlines.txt`, `smoke-evidence-*.txt`, `app-instance-*.log`, etc.), plus an explicit deny-list of forbidden filenames (`token*.txt`, `*.key`, `*.pem`, `id_rsa*`, `id_ed25519*`, `servers.json`, `state.json`, `*marker*.txt`, `ctrl_info.txt`, `*.sig`).
2. **Dedicated `evidence/` staging directory (R1):**
   - A small helper `scripts/ci/stage_evidence.py` copies ONLY allow-listed files from source paths into `<runner_temp>/evidence/<artifact-name>/`.
   - Every evidence `actions/upload-artifact` step in `ci.yml` uploads ONLY its `evidence/<artifact-name>/` folder (never raw `/tmp/...` or `windows-smoke-evidence` directly).
   - Build-package uploads (`.deb`, `.AppImage`, `.exe`, `.dmg`) remain separate build artifacts, or are explicitly distinguished in `tests/test_ci_evidence.py` (with the scanner also verifying no secret files exist in any evidence upload).
3. **Pre-upload scanner (`scripts/ci/scan_evidence.py`, R2):**
   - Runs as its own step with `if: always()` immediately before every evidence `actions/upload-artifact` step.
   - Fails non-zero if the folder contains:
     - any forbidden filename (`token-*.txt`, `token.txt`, `*.key`, `*.pem`, `id_rsa*`, `id_ed25519*`, `servers.json`, `state.json`, `*marker*.txt`, `ctrl_info.txt`);
     - any file matching context-aware secret content patterns (`-----BEGIN ... PRIVATE KEY-----`, GitHub token prefixes `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`/`github_pat_`, `Authorization: Bearer <non-redacted>`, and context-matched `token`/`ctrl_secret`/`auth_secret` hex values — avoiding false positives on ordinary SHA-256 digests);
     - any file larger than 50 MB (52,428,800 bytes);
     - any symlink or file outside the `evidence/` root.
   - Prints ONLY the offending path and rule name — **never the matched secret value**.
   - The subsequent `upload-artifact` step uses `if: always() && steps.<scan_id>.outcome == 'success'`, so a failed scan blocks the upload and fails the job.
4. **Deferred L4 app-instance failure log dump:**
   - Included ONLY via `stage_evidence.py` (redacted, allow-listed `app-instance-*.log`) and scanned by `scan_evidence.py`.
5. **Workflow permissions (R3):** unchanged (no new permissions added). Every changed line in `ci.yml` will be listed in the implementation PR.
6. **Docs:** Add `docs/developer/ci-evidence.md` documenting what is uploaded and how to add a file to `scripts/ci/evidence_allowlist.json`.

## Tests

- **T1 (`tests/test_ci_evidence.py`):** unit tests for `scan_evidence.py`:
  - planted fake token file caught;
  - planted OpenSSH private-key header (`-----BEGIN OPENSSH PRIVATE KEY-----`) caught;
  - planted >50 MB file caught;
  - clean `evidence/` folder passes;
  - stdout/stderr of scanner NEVER contains the planted secret string.
- **T2 (`tests/test_ci_evidence.py`):** parses `.github/workflows/ci.yml` and asserts every evidence `upload-artifact` uploads only an `evidence/` path and is immediately preceded by `scan_evidence.py` with `if: always()` and gated on scan success.
- **T3:** full PR CI run green, listing every uploaded artifact's filenames (names only) in the PR body.

## Security

- **Attack surface:** public GitHub Actions artifacts downloadable by anyone.
- **Untrusted inputs:** logs, stdout/stderr, and files written during smoke/E2E runs.
- **How constrained:** default-deny allow-list staging + mandatory pre-upload content/filename/size scanner that fails the job and blocks upload without printing secret values.

## Estimated size

~240 non-test lines, ~220 test lines.
