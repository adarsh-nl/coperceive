# CI Evidence Artifacts and Secret Scanning

Workflow artifacts on a public repository can be downloaded by anyone. Every diagnostic, screenshot, media, or benchmark evidence upload in `.github/workflows/ci.yml` and `.github/workflows/viewer-bench.yml` therefore goes through a two-step gate:

1. **Allow-list staging (`scripts/ci/stage_evidence.py`)** copies only allow-listed regular files from source directories into a dedicated `evidence/<artifact-name>/` directory. Symlinks, paths escaping the source root, denied filenames (`*token*`, `*.key`, `*.pem`, `*.sig`, `id_rsa*`, `id_ed25519*`, `*marker*.txt`, `state*.json`, `servers*.json`, etc.), and files larger than 50 MiB are rejected.
2. **Pre-upload secret scanner (`scripts/ci/scan_evidence.py`)** scans the staged `evidence/` folder immediately before `actions/upload-artifact`. If it finds any symlink, path escape, oversized file, denied filename, secret-bearing filename, private key header, GitHub token prefix, bearer authorization header, or context-matched app token, the scan step fails non-zero and blocks the upload (`if: always() && steps.<scan_id>.outcome == 'success'`). The scanner prints only the offending relative path and rule name — never the matched secret value.

## What is uploaded

- **`ci.yml` evidence artifacts** (staged & scanned): `viewer-screenshots`, `viewer-media`, `landing-page-media`, `desktop-linux-screenshots`, `desktop-windows-smoke-evidence`, `desktop-windows-screenshots`, `desktop-e2e-screenshots`.
- **`viewer-bench.yml` evidence artifact** (staged & scanned): `viewer-bench-<OS>`.
- **Build-package uploads (not evidence):** desktop installer artifacts in `ci.yml` (`coperceive-desktop-linux-deb`, `coperceive-desktop-linux-appimage`, `coperceive-desktop-windows-x86_64`, `coperceive-desktop-macos-arm64`) and release assets in `release.yml` (which legitimately ship `.sig` updater signature files) are not passed through the evidence scanner.

## How to add a new evidence file

1. Add its extension (if not already present) to `allowed_extensions` in `scripts/ci/evidence_allowlist.json` and confirm its filename does not match `denied_filename_globs`.
2. In the workflow, add a staging + scanning step immediately before `actions/upload-artifact` that stages into `<temp>/evidence/<artifact-name>` and runs `python scripts/ci/scan_evidence.py <temp>/evidence/<artifact-name>`.
3. Gate the `actions/upload-artifact` step on `steps.<scan_id>.outcome == 'success'` (with `if: always() && ...` when the upload runs on failure) and point `path:` strictly at `<temp>/evidence/<artifact-name>`.
4. Run `pytest tests/test_ci_evidence.py` to verify the allow-list, scanner, and workflow wiring.
