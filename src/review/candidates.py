"""Guarded writers: the review loop writes ONLY flat files inside candidates/ (proposals) or reports/.

A name must be a plain file name (no separators, no '..', no drive or absolute path) and is created exclusively:
an existing proposal is never overwritten. Nothing here can reach config/, specs/ or research/.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _guarded_write(name: str, content: str, directory: Path) -> Path:
    if not isinstance(name, str) or not _NAME.match(name) or ".." in name:
        raise ValueError(f"refusing unsafe file name {name!r}")
    base = Path(directory).resolve(strict=True)
    target = (base / name).resolve()
    if target.parent != base:
        raise ValueError(f"refusing path outside {base}: {name!r}")
    tmp = base / f".{name}.tmp"
    with open(tmp, "x", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.link(tmp, target)                 # atomic create-if-absent
    except FileExistsError:
        tmp.unlink()
        raise
    except OSError:                          # filesystems without hard links: exclusive create instead
        tmp.unlink()
        with open(target, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        return target
    tmp.unlink()
    return target


def write_candidate(name: str, content: str, *, candidates_dir: Path) -> Path:
    return _guarded_write(name, content, candidates_dir)


def write_report(name: str, content: str, *, reports_dir: Path) -> Path:
    return _guarded_write(name, content, reports_dir)
