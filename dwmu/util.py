from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

_USE_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
if os.name == "nt" and _USE_COLOR:
    os.system("")  # enable ANSI colors in Windows consoles


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _USE_COLOR else s


def log(msg: str) -> None:
    print(msg, flush=True)


def ok(msg: str) -> None:
    print(_c("32", "  OK   ") + msg, flush=True)


def warn(msg: str) -> None:
    print(_c("33", "  WARN ") + msg, flush=True)


def err(msg: str) -> None:
    print(_c("31", "  FAIL ") + msg, flush=True)


def head(msg: str) -> None:
    print("\n" + _c("1;36", msg), flush=True)


def sha1_file(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_name(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_. " else "_" for ch in s).strip() or "unnamed"
