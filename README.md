<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/wordmark-outlined.svg">
    <img alt="Coperceive" src="assets/brand/wordmark-light-outlined.svg" width="260">
  </picture>
</p>

A fast, native desktop application and multi-agent perception data library for collaborative autonomous driving research.

![Coperceive dark-mode 3D viewer streaming Griffin scene Town03-000 from an HPC cluster, showing Vehicle 1's orange LiDAR point cloud, Drone 1 at 27.0 m altitude with translucent projected camera frustums, 50 3D bounding boxes with Bus 145 selected in the inspector, live vehicle telemetry, and the synchronized vehicle and drone camera strip.](docs/media/viewer-griffin-town03.png)
<sub>A Griffin scene (CARLA Town03, vehicle and drone) streamed from a Slurm cluster. Griffin is MIT-licensed: github.com/wang-jh18-SVM/Griffin.</sub>

---

## Download

Get the latest release for your platform from [GitHub Releases](https://github.com/adarsh-nl/coperceive/releases/latest):

- **macOS Apple Silicon (`arm64` `.dmg`)**: `Coperceive_<version>_aarch64.dmg` (Apple Silicon only from v0.1.3 on)
- **Windows (`x86_64` NSIS `.exe`)**: `Coperceive_0.1.1_x64-setup.exe`
- **Linux (`x86_64` `.AppImage` & `.deb`)**: `Coperceive_0.1.1_amd64.AppImage` and `Coperceive_0.1.1_amd64.deb`

*Note for Intel Mac users:* macOS builds are Apple Silicon only from v0.1.3 on; Intel Mac users stay on [v0.1.2](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.2) (the last Intel release).

*Note for Linux users:* In-app updates are supported when running from the portable `.AppImage`. Debian/Ubuntu (`.deb`) installations are managed through your package manager; update via `apt` or by downloading the latest `.deb` from GitHub Releases.

*Note for Windows users:* Unsigned release builds trigger Windows SmartScreen on first run. Click **More info** → **Run anyway** to launch the installer.

---

## What It Does

- **Interactive 3D Scene Viewer**: Inspect multi-agent LiDAR point clouds, 3D bounding boxes, camera frustums, and agent trajectories with timestamped multi-agent playback.
- **Cluster Datasets over SSH**: Browse remote cluster directories, index dataset splits, and stream scenes directly over an SSH pipe with zero Slurm compute jobs required for viewing.
- **Parallel Slurm Array Preparation**: Prepare large cluster datasets into schema 1 formats using Slurm job arrays with IO-threaded cold reads and configurable filesystem budgets.
- **Camera Filmstrip & Projections**: Browse multi-agent camera feeds in a scrolling filmstrip, project LiDAR points onto camera images with depth coloring, and align CARLA OpenDRIVE HD road maps.
- **Local Library & Validation**: Organize local dataset roots, validate schema 1 scenes with automated synchronisation and geometry checks, and inspect dataset splits.
- **Privacy-Preserving Diagnostics**: Built-in crash detection and local diagnostics bundle with automatic redaction of tokens, private keys, hostnames, and user paths.

---

## Supported Datasets

| Dataset | Modalities | Agents | Licence Status | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Griffin** | LiDAR, Camera, Poses | Drone + Vehicle | [MIT](https://github.com/wang-jh18-SVM/Griffin/blob/main/LICENSE.txt) | Supported |
| **OPV2V** | LiDAR, Camera, Poses, Boxes | Multi-Vehicle | See [dataset terms](https://mobility-lab.seas.ucla.edu/opv2v/) | Supported |
| **V2XSet** | LiDAR, Camera, Poses, Boxes | Vehicle + Infrastructure (RSU) | See [dataset terms](https://github.com/DerrickXuNu/v2x-vit) | Supported |
| **V2V4Real** | LiDAR, Poses, Boxes (LiDAR only) | Multi-Vehicle | See [dataset terms](https://github.com/ucla-mobility/V2V4Real) | Supported (LiDAR); visual orientation check pending |
| **DAIR-V2X-C** | LiDAR, Camera, Poses, Boxes | Vehicle + Infrastructure | See [dataset terms](https://github.com/AIR-THU/DAIR-V2X) | Adapter merged; not yet tested on real sensor data |
| **V2X-Real** | LiDAR, Poses, Multi-Class Boxes | Vehicle + Infrastructure (RSU) | See [dataset terms](https://github.com/ucla-mobility/V2X-Real) | Manifest tested on synthetic fixtures only |

---

## Release Notes

### v0.1.1
- **First-run demo mode**: Empty libraries offer an offline 3-agent cooperative junction demo scene (`demo-junction`: `cav-a`, `cav-b`, and `rsu`, 100 frames at 10 Hz, no drone, no map, and one synthetic prediction run `demo` labelled "synthetic predictions", generated on demand by the bundled Python runtime into `<state_dir>/demo/`) alongside a one-click shortcut to the Griffin `dev` sample in Get Data (#142, #152).
- **Viewer styles & "seen by" colouring**: Choose Classic, Studio, Instrument, or Cinema in `Settings → Viewer → Style`, and colour boxes by observer (`both`, `ego only`, `other agent`) on datasets with shared cross-agent track IDs (OPV2V and Griffin) (#144).
- **Installers & auto-updates across 3 operating systems**: Windows NSIS installer (`.exe`) with silent install/uninstall, Linux Debian package (`.deb`) and AppImage, and macOS Apple Silicon (`arm64`) and Intel (`x86_64`) disk images (`.dmg`) with bundled standalone Python runtime and a 4-target `latest.json` updater manifest (#134, #140, #148). The Intel Mac build is cross-compiled and tested under Rosetta 2 emulation in CI, but remains untested on bare-metal Intel Mac hardware until verified.
- **Evaluation, reproducibility & paper export**: Multi-run comparison breakdowns, worst-frame failure ranking, seeded robustness perturbations (`#136`), secret-scrubbed reproducibility cards (`#137`), Overleaf `.zip` paper bundle export (`#138`), and secret-free lab server profile sharing (`#139`).
- **V2V4Real 10 Hz playback & optional cameras**: V2V4Real plays at 10 Hz (0.1 s per frame) and camera records are optional per manifest for LiDAR-only dataset validation (#132).
- **Windows & Linux platform behaviour**: Native window decorations on Windows and Linux, application menu with `Ctrl` shortcuts, dynamic reveal in file manager ("Show in Explorer", "Show in folder", "Show in Finder"), Windows OpenSSH support (`ControlMaster=no`), pause/resume for download jobs on Windows, strict ACL checks on credentials and state files, and pure Rust zip diagnostics export (#129).
- **Security & dependency updates**: Upgraded to Pillow 13.0.0 in `uv.lock` and tokio 1.54.1, restricted image decoding to PNG/JPEG, and dropped Python 3.10 support (minimum Python is 3.11) following Pillow 13's deprecation (#130). Note that the released v0.1.0 app already bundled Pillow 13.0.0.
- **Dataset adapters & detection**: Built-in adapters and directory detection for real-world V2V4Real (LiDAR-only test split, box angles in degrees `[roll, yaw, pitch]`, #126, #131), DAIR-V2X-C cooperative formats (#126), and generic multi-view scenes (#133).
- **CARLA town road maps**: One-click download and alignment for CARLA OpenDRIVE HD road maps with package-verified (Town03, Town06, Town07, Town10HD) and matching public mirrors (not checked against the CARLA package: Town01, Town02, Town04, Town05) (#128).
- **Cross-platform desktop foundation & diagnostics**: Windows and Linux build configurations, headless smoke test pipelines in CI (#122), and cross-platform system log, app data, and clipboard abstractions.
- **Hardened release packaging**: Strict asset packaging in release workflows and automated push CI triggers for `release/**` branches.
- *Full details: [v0.1.1 Release Notes](docs/release/v0.1.1-notes.md) · [CHANGELOG.md](CHANGELOG.md)*

### v0.1.0 (2026-11-05)
- **Native macOS desktop app**: Tauri-based desktop application with unified toolbar and redesigned layout.
- **Zero-Slurm-job viewing**: Read and stream prepared remote cluster scenes over a single SSH connection without running compute jobs.
- **Dense, calm UI overhaul**: Redesigned Library, Get Data, Servers, and Dataset View matching the design specification.
- **Camera filmstrip**: Multi-agent scrolling camera filmstrip with active-camera split view and depth-colored LiDAR point overlay.
- **Crash diagnostics**: Automated crash recording and user-initiated diagnostics dialog with strict secret redaction.
- *Full release: [v0.1.0 Release](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.0) · [CHANGELOG.md](CHANGELOG.md)*

---

## Quick Start

### Local Folder
Launch the local viewer server or drag a scene directory into the Coperceive desktop app:
```bash
# Start the local server
coperceive serve --root /path/to/scenes
```
Open `http://127.0.0.1:8731` in your browser, or open the Coperceive desktop application.

Without a token the server binds `127.0.0.1:8731` and answers only requests addressed to `127.0.0.1`, `localhost` or `[::1]` on that port, so a page under another hostname cannot reach it even when that name resolves to 127.0.0.1. That does not keep out other users of the same machine. On a shared node, behind a proxy (`--root-path`), or on any other host, set a token with `COPERCEIVE_TOKEN` or `--token-file` and enter it in the page's Bearer token field. The token file must be a regular file you own, not a symbolic link, with mode 0600 or 0400. With a token, every `/api` route requires it, whatever `--root-path` is.

### HPC over SSH
1. In the desktop application, navigate to **Servers** (or **Settings → Servers**).
2. Add an SSH profile with your login host, username, and SSH identity file.
3. Browse remote directories, detect datasets, index splits, and stream scenes directly.

---

## Build from Source

### Prerequisites
- Python 3.11 to 3.13
- Node.js 20+ and npm
- Rust 1.80+ with Cargo

### Instructions
```bash
# 1. Clone repository
git clone https://github.com/adarsh-nl/coperceive.git
cd coperceive

# 2. Python environment & library
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[app,dev]"

# 3. Build web static assets
cd web
npm ci --legacy-peer-deps
cd ..
bash scripts/build_web_static.sh

# 4. Build desktop application
cd src-tauri
cargo build --release
```
The compiled application binary will be located in `src-tauri/target/release/`.

---

## Contributing

We welcome contributions! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for setup guidelines and code standards, and review our [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) before participating.

To report security concerns, please see [SECURITY.md](SECURITY.md). For support channels and questions, see [SUPPORT.md](SUPPORT.md). For accessibility information, see [ACCESSIBILITY.md](ACCESSIBILITY.md).

---

## License

This project is licensed under the Apache-2.0 License. See [LICENSE](LICENSE) for details.

---

## Acknowledgements

Inspired by [py123d](https://github.com/kesai-labs/py123d) (Coperceive is a clean-room implementation).

This work is part of the project STEADFAST - Swarm Technology Enabling Advanced Drone-Facilitated Active Support Tactics for Military and First Responder Operations, with file number KICH1.VE04.22.004, of the research programme "Collaboration between humans and (semi-)autonomous systems" under the Dutch Knowledge and Innovation Covenant (KIC) grant <https://doi.org/10.61686/SVBGA49631>, which is (partly) financed by the Dutch Research Council (NWO).
