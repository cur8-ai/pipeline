"""One GPU job at a time across all of Cur8 (0.14.0, #11, decided 7 Dec 2026).

Step 3, Step 4 and each Step 5 sub-step take the GPU turn before using cur8-ml, cur8-enhance or Ollama. A job that
wants the GPU while another holds it waits and says so ("waiting for GPU", with who holds it and for how long).
The turn is a lock file beside the manifest (fcntl), so it works across processes (web UI jobs and the command
line) and is freed by the operating system if a job dies.
"""

from __future__ import annotations

import fcntl
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path


def lock_path(cfg) -> Path:
    return Path(cfg.manifest).parent / "gpu.lock"


def holder(cfg) -> str:
    try:
        return lock_path(cfg).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@contextmanager
def gpu_turn(cfg, what: str, poll: float = 5.0):
    """Hold the GPU turn for `what` (e.g. "Step 5 enhance"). Waits, showing a live line, while another job has it."""
    path = lock_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+", encoding="utf-8")
    try:
        start = time.monotonic()
        said = 0.0
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                waited = time.monotonic() - start
                if waited - said >= 30 or not said:
                    print(f"[waiting for GPU] {what}: held by {holder(cfg) or 'another job'} - waiting "
                          f"{int(waited // 60)} min {int(waited % 60)} s", file=sys.stderr, flush=True)
                    said = waited or 0.001
                time.sleep(poll)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{what} (pid {os.getpid()}, since {time.strftime('%H:%M:%S')})")
        fh.flush()
        yield
    finally:
        try:
            fh.seek(0)
            fh.truncate()
            fh.flush()
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()
