# Install

Install a released desktop build from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest), or install the Python library from a source checkout. Dataset files are not in the repository.

## Released desktop builds

Each release publishes installers matching the `v0.1.4` asset naming pattern *(example `v0.1.4` filenames below are unverified until the `v0.1.4` release assets exist)*:

| Platform | Asset pattern | Example (`v0.1.4`, unverified until release assets exist) |
| --- | --- | --- |
| macOS Apple Silicon (`arm64`, macOS 13.0+) | `Coperceive_<version>_aarch64.dmg` | `Coperceive_0.1.4_aarch64.dmg` |
| Windows x64 (`x86_64`) | `Coperceive_<version>_x64-setup.exe` | `Coperceive_0.1.4_x64-setup.exe` |
| Linux x64 (`x86_64`, AppImage) | `Coperceive_<version>_amd64.AppImage` | `Coperceive_0.1.4_amd64.AppImage` |
| Linux x64 (`x86_64`, Debian / Ubuntu) | `Coperceive_<version>_amd64.deb` | `Coperceive_0.1.4_amd64.deb` |

Intel Macs: v0.1.2 is the last version (see [ADR 0022](../adr/0022-drop-macos-intel.md) and the [v0.1.2 release page](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.2)).

### Signing status

`.github/workflows/release.yml` signs updater archives with the Tauri updater minisign keypair (so in-app updates are cryptographically verified), and does not configure Apple Developer code signing/notarisation or Windows Authenticode code signing. Expect OS first-run prompts on macOS and Windows.

## Platform installation and first run

### macOS (Apple Silicon)

1. Download `Coperceive_<version>_aarch64.dmg` from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest).
2. Open the `.dmg` and drag `Coperceive.app` into `/Applications` *(interactive Finder drag: unverified; headless `hdiutil attach` + copy + smoke test verified on GitHub Actions `macos-15` runner in `.github/workflows/release.yml`)*.
3. **First-run warning *(unverified interactively)*:** Because the `.dmg` is not notarised by Apple, macOS Gatekeeper may block a normal double-click with a warning that the developer cannot be verified:
   - **macOS 13–14:** Right-click (or Control-click) `Coperceive.app` in `/Applications`, choose **Open**, and confirm **Open** in the dialog.
   - **macOS 15 (Sequoia) and later:** Launch `Coperceive.app` once so Gatekeeper records the block, then open **System Settings → Privacy & Security** and choose **Open Anyway**.

### Windows (x64)

1. Download `Coperceive_<version>_x64-setup.exe` from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest).
2. Run the NSIS installer; it installs for the current user (`installMode: currentUser` in `src-tauri/tauri.conf.json`) *(interactive GUI wizard: unverified; silent `/S` install, smoke test, and silent uninstall verified on GitHub Actions `windows-latest` runner in `.github/workflows/ci.yml` and `release.yml`)*.
3. **First-run warning *(unverified interactively)*:** Because the installer does not carry an Authenticode signature, Windows Defender SmartScreen may display "Windows protected your PC". Choose **More info**, then **Run anyway**.

### Linux (x64)

#### AppImage

1. Download `Coperceive_<version>_amd64.AppImage` from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest).
2. Mark it executable and launch it *(verified on GitHub Actions `ubuntu-22.04` runner in `.github/workflows/ci.yml` and `release.yml`)*:

```bash
chmod +x Coperceive_<version>_amd64.AppImage
./Coperceive_<version>_amd64.AppImage
```

3. **First-run requirements:** AppImage execution uses FUSE (`libfuse2` on Ubuntu 22.04 / Debian). If FUSE is unavailable, extract and run with `--appimage-extract-and-run` *(unverified)*.

#### Debian / Ubuntu (`.deb`)

1. Download `Coperceive_<version>_amd64.deb` from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest).
2. Install with `apt` so runtime dependencies (`libwebkit2gtk-4.1-0`, `libgtk-3-0`) are resolved *(verified on GitHub Actions `ubuntu-22.04` runner in `.github/workflows/ci.yml` and `release.yml`)*:

```bash
sudo apt-get install ./Coperceive_<version>_amd64.deb
```

3. Launch `coperceive-desktop` from your application menu or terminal.

## Updating

- **macOS (Apple Silicon), Windows x64, and Linux AppImage:** Coperceive checks `latest.json` on GitHub Releases automatically on launch and every 6 hours (controlled by **Settings → Automatically download updates**), or manually via **Help → Check for Updates…**. See [Desktop updates](../desktop/updates.md) for details.
- **Linux `.deb`:** In-app updates do not apply to `.deb` installs. Update by installing a newer `.deb` with `sudo apt-get install ./Coperceive_<version>_amd64.deb`.

## Uninstalling

Removing the application leaves your local datasets (`coperceive-data`) and app data directories intact unless you delete them yourself.

- **macOS:** Drag `Coperceive.app` from `/Applications` to the Trash *(unverified interactively)*.
- **Windows:** Uninstall Coperceive from **Settings → Apps → Installed apps** (or run the uninstaller in the install directory under `%LOCALAPPDATA%`) *(silent `/S` uninstall verified on GitHub Actions `windows-latest` runner; interactive Settings UI unverified)*.
- **Linux AppImage:** Delete the `.AppImage` file.
- **Linux `.deb`:** Run `sudo dpkg -r coperceive` (or `sudo apt-get remove coperceive`) — the `.deb` package name `coperceive` and `sudo dpkg -r coperceive` removal were verified on the GitHub Actions `ubuntu-22.04` runner (job `157597882313`, `.github/workflows/ci.yml:561-562`; `apt-get remove` fallback unverified directly).

## Where Coperceive keeps its data

All paths below come from `src-tauri/src/platform/{macos,windows,linux}.rs`. Setting `COPERCEIVE_STATE_DIR` overrides the state, server-profile, and default library locations.

| Data | macOS | Windows | Linux |
| --- | --- | --- | --- |
| App state (`state.json`) | `~/Library/Application Support/nl.adarsh.coperceive/state.json` | `%LOCALAPPDATA%\Coperceive\state\state.json` | `$XDG_DATA_HOME/nl.adarsh.coperceive/state.json` (default `~/.local/share/nl.adarsh.coperceive/state.json`) |
| Cluster profiles (`servers.json`) | `~/Library/Application Support/nl.adarsh.coperceive/servers.json` | `%LOCALAPPDATA%\Coperceive\servers.json` | `$XDG_DATA_HOME/nl.adarsh.coperceive/servers.json` (default `~/.local/share/nl.adarsh.coperceive/servers.json`) |
| Logs | `~/Library/Logs/Coperceive` | `%LOCALAPPDATA%\Coperceive\logs` | `$XDG_STATE_HOME/coperceive` (default `~/.local/state/coperceive`) |
| Default local library | `~/coperceive-data` | `%USERPROFILE%\coperceive-data` | `~/coperceive-data` |

While a local viewer server is running, Coperceive also creates a per-server private temporary folder (`coperceive-local-<pid>-<id>`) inside the OS temporary directory, which is removed when the server stops (except its log file after a failed start; see [HPC and viewer](../desktop/hpc-and-viewer.md)).

## Library checkout (from source)

Building the desktop application from source requires Python 3.11 to 3.13, Node.js 20 or newer, and Rust 1.80 or newer. To install the Python library from a checkout:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[app,dev]"
```

## This documentation site

```bash
pip install -r requirements-docs.txt
mkdocs build --strict
```

`requirements-docs.txt` pins MkDocs 1.6.1 and Material 9.7.7, the pair named in [ADR 0005](../adr/0005-docs-generator.md). The `docs` extra in `pyproject.toml` uses the same pins.

## More detail

- [Desktop updates](../desktop/updates.md)
- [HPC and viewer](../desktop/hpc-and-viewer.md)
- [ADR 0022: Drop macOS Intel builds](../adr/0022-drop-macos-intel.md)
