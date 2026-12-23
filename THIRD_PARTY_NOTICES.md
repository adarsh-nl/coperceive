# Third-party notices

This repository does not redistribute Griffin recordings. Download them from the publishers.

## Griffin toolkit

The reader was written from the public dataset layout and from files in the release. It does not copy the toolkit’s source. The toolkit’s licence, fetched from `LICENSE.txt` on 2026-10-15, is:

```
MIT License

Copyright (c) [2025] [Jiahao Wang]

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

The Hugging Face dataset card YAML says `license: mit`. That covers the software the card is attached to. It is not permission to commit the recordings here.

## CARLA

Town OpenDRIVE files are read from the CARLA 0.9.15 package, `https://downloads.carlasim.com/Linux/CARLA_0.9.15.tar.gz`. CARLA is MIT, `https://github.com/carla-simulator/carla`. The `.xodr` bytes and the derived map directories are not committed. `coperceive maps fetch` writes them outside this repository.

## OpenCOOD

The OpenCOOD model plugin (`plugins/opencood/`) calls an OpenCOOD checkout that the user has installed in their own environment. OpenCOOD is a runtime dependency used through that installation. It is not vendored, not installed by a Coperceive package and not distributed with Coperceive, and no OpenCOOD checkpoint, configuration file or dataset frame is committed here.

OpenCOOD is not Apache-2.0. Its `LICENSE`, read at `https://github.com/DerrickXuNu/OpenCOOD/blob/main/LICENSE` on 2026-11-06, is the "Academic Software License: © 2021 UCLA Mobility Lab": academic or nonprofit researchers may use it free of charge for educational or academic research, transferring the software or derivatives to any other person or entity is prohibited, and commercial entities must contact the licensor. Individual source files also carry a `License: TDG-Attribution-NonCommercial-NoDistrib` header. The `LICENSE` file of the checkout at commit `31ba160`, which the strict-load review in `docs/design/opencood-zoo.md` used, has that title and those terms (read 2026-12-21). Check the licence of your own checkout before use; commercial or redistributed use needs a licence review. The checkpoint archives a user passes to the plugin are not distributed with Coperceive, and their licence is unknown here. `docs/models/opencood.md` has the details.

## Python and JavaScript dependencies

NumPy, PyArrow, Pillow, FastAPI, Uvicorn, Pydantic, huggingface_hub, and the development tools are installed from PyPI under their own licences. They are not vendored. MP4 export runs a system `ffmpeg` when it is on `PATH`. That binary is not vendored.

The browser build bundles the direct `web/` dependencies. Their `package.json` licence fields at install time:

| Package | Licence field |
| --- | --- |
| react, react-dom | MIT |
| @tanstack/react-query | MIT |
| @radix-ui/react-label | MIT |
| openapi-fetch | MIT |
| three | MIT |
| @tauri-apps/plugin-notification | MIT OR Apache-2.0 |
| @fontsource-variable/geist, @fontsource-variable/geist-mono | OFL-1.1 |
| @fontsource/ibm-plex-sans, @fontsource/ibm-plex-mono | OFL-1.1 |

Transitive licences ship inside the built assets. `web/node_modules` is not committed.

## Bundled Fonts: Geist and Geist Mono

The desktop and web applications bundle Geist and Geist Mono variable fonts offline via `@fontsource-variable/geist` and `@fontsource-variable/geist-mono` (version 5.3.0). No runtime requests are made to Google Fonts or other CDN endpoints.

- **Source:** https://github.com/vercel/geist-font (packaged at https://fontsource.org/fonts/geist and https://fontsource.org/fonts/geist-mono)
- **Version:** 5.3.0
- **Licence:** SIL Open Font License, Version 1.1 (OFL-1.1)

```
Copyright 2024 The Geist Project Authors (https://github.com/vercel/geist-font)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is available with a FAQ at: http://scripts.sil.org/OFL
```
