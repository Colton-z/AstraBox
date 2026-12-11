"""``python -m astrabox.cli`` entry point."""

from __future__ import annotations

from astrabox.cli import _isolate_cwd_from_sys_path, main

_isolate_cwd_from_sys_path()

if __name__ == "__main__":
    raise SystemExit(main())
