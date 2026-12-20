# Desktop updates

Coperceive checks GitHub Releases for a newer build on macOS, Windows, and Linux and asks before restarting. The check is not Apple code signing. It uses a Tauri updater keypair. The private key must never be committed, pasted into a chat, or written into `state.json`, logs, or this file.

The public key that used to be in `src-tauri/tauri.conf.json` matched a private key that was committed in `docs/updater-secrets.md` (commit `e7f6fef`). Treat that keypair as public. It was replaced on 2026-10-30: the current public key (minisign key id `9AB294B56FC3C444`) is in `src-tauri/tauri.conf.json`, and its private key and password exist only on the maintainer's Mac and in the GitHub Actions secrets below.

## What to generate

On your Mac, with the Tauri CLI installed in `web/`:

```bash
cd web
npx tauri signer generate -w "$HOME/coperceive-updater.key"
```

The command asks for a password. Remember it. It writes:

- a private key file (keep this on your machine, not in git)
- a public key printed in the terminal

## What to paste

1. Public key only (`cat ~/coperceive-updater.key.pub`), into `src-tauri/tauri.conf.json` at `plugins.updater.pubkey`. Commit that public key.
2. GitHub repository secret `TAURI_SIGNING_PRIVATE_KEY`: the contents of the private key file.
3. GitHub repository secret `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`: the password you chose. If you left the password empty, set the secret to an empty string.

Settings → Secrets and variables → Actions. Do not put either secret in the repo.

## What a tag does

`.github/workflows/release.yml` runs on tags `v*`:

1. It turns on `bundle.createUpdaterArtifacts` in the CI workspace only (ordinary CI builds have no signing key, so the committed config leaves it off). The step fails if `TAURI_SIGNING_PRIVATE_KEY` is not set.
2. The Tauri bundler builds the unsigned dmg plus `Coperceive.app.tar.gz` and `Coperceive.app.tar.gz.sig`.
3. `scripts/desktop/write_latest_json.py` writes `latest.json` from the signature and the bundle version. The bundler does not write this file (Tauri's docs leave it to tauri-action or to you). The script refuses a tag that does not match the bundle version, because an app that reports the old version after updating would be offered the same update forever.
4. The dmg, archive, signature and `latest.json` are uploaded to the GitHub Release.

The app reads:

`https://github.com/adarsh-nl/coperceive/releases/latest/download/latest.json`

The in-app banner can still be exercised in CI against a mock `latest.json` (`COPERCEIVE_UPDATE_URL`). That mock does not install a build.

## What the app does

- On launch, and again every 6 hours, if Settings → Automatically download updates is on (the default, stored in `state.json` as `auto_download_updates`).
- Help → Check for Updates… reports checking, up to date, or an error with Retry.
- On an Intel Mac running v0.1.2, the last Intel version: nothing appears on the background check, and Help → Check for Updates… answers "Coperceive v0.1.2 is the last version for Intel Macs." The Intel build says the same when it runs on an Apple Silicon Mac; install the Apple Silicon build from the release page there.
- The running version is shown in Settings → Updates (`Coperceive <version>`) and in About Coperceive (the Coperceive menu on macOS, Help on Windows and Linux), from v0.1.3 on.
- A newer manifest shows a card in the sidebar, just above Settings: "New update available" and "coperceive X is ready", with What's new, Install, and a ✕ button named Later. What's new shows the release notes. Install restarts the app into the new version; while it works the card says "Downloading update…", and a failed install shows the error with Retry. Later hides the card and leaves the running app alone; the card comes back when you choose Help → Check for Updates… or start the app again. With the sidebar collapsed, a dot on its toggle marks the update, and in the viewer window "Update ready" in the top bar brings the main window forward. Install does not restart the app during the automated UI test.

## Platform update behavior

- **macOS (Apple Silicon only from v0.1.3 on)**: Checks `latest.json` for `darwin-aarch64`, downloads `Coperceive_aarch64.app.tar.gz`, and prompts to restart into the new version. Intel Mac builds end after [v0.1.2](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.2); Intel Mac users stay on v0.1.2. Intel Mac users on v0.1.1: download v0.1.2 manually from the [v0.1.2 release page](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.2).
- **Windows (x86_64)**: Checks `latest.json` for `windows-x86_64`, downloads the NSIS installer executable (`Coperceive_<version>_x64-setup.exe`), and applies the update.
- **Linux (AppImage)**: In-app updates replace the running `.AppImage` executable in-place.
- **Linux (Debian / Ubuntu `.deb`)**: In-app updates do not apply to `.deb` package installs. The background updater suppresses the sidebar update card so an un-installable update is never offered; a manual check via **Help → Check for Updates…** informs the user to update with `apt` or download the new `.deb` from GitHub Releases.

Opening an unsigned dmg still needs right-click → Open the first time. That is separate from this keypair.
