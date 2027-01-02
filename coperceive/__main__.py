# SPDX-License-Identifier: Apache-2.0
"""``python -m coperceive`` and the ``coperceive`` command.

``--version`` is answered here, without the parser: the desktop app asks it over SSH to see
whether a server has coperceive, and on a busy login node every module takes a while to open.
"""

import sys


def main() -> None:
    if sys.argv[1:] == ["--version"]:
        from coperceive._version import version

        print(f"coperceive {version()}", flush=True)
        return
    from coperceive.cli import main as run

    run()


if __name__ == "__main__":
    main()
