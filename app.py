#!/usr/bin/env python3
"""Launch the YouTube University desktop application.

Usage::

    python app.py                # start the GUI
    python app.py --selftest     # run the live smoke test, write data/selftest.log, exit

The same entry point is used by the compiled ``YouTubeUniversity.exe``.
"""

import sys
import traceback
from pathlib import Path

# Make the package importable when this file is launched from anywhere
# (double-click, shortcut, another working directory, ...).
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _run_selftest() -> int:
    """Headless smoke test that also works in a windowed (console-less) build.

    The CLI self-test output is redirected to ``<data dir>/selftest.log`` and
    the process exits with the self-test's exit code (0 = OK).
    """
    from youtube_university import config

    config.ensure_data_dir()
    log_path = config.DATA_DIR / "selftest.log"
    code = 1
    with open(log_path, "w", encoding="utf-8") as fh:
        old_stdout, old_stderr = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = fh
        try:
            from youtube_university.cli import main as cli_main

            code = int(cli_main(["selftest"]))
        except SystemExit as exc:
            code = int(exc.code or 0)
        except Exception:  # noqa: BLE001 - record anything that went wrong
            traceback.print_exc()
            code = 1
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr
    return code


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(_run_selftest())

    from youtube_university.gui import main

    main()
