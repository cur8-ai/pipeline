"""Rewrite stored paths after Cur8's own data folder moves (#143).

`cur8 relocate-data --from OLD --to NEW [--dry-run]`: in the manifest and the triage database, every text value that
contains OLD/ (a path under the old folder, also inside JSON lists) gets NEW/ in its place. Use it once, after the
folder itself has been moved (e.g. /mnt/appdata/imagelibrary/imagepipe -> /mnt/appdata/imagelibrary/cur8). Files
are not touched - only what the databases say about where they are. The dry run counts what would change.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from imagepipe.progress import Progress


def say(msg: str) -> None:
    print(msg, flush=True)


def _text_columns(db) -> list[tuple[str, str]]:
    out = []
    for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        for r in db.execute(f'PRAGMA table_info("{t}")'):
            if (r[2] or "").upper() in ("TEXT", "") and r[1]:
                out.append((t, r[1]))
    return out


def relocate(paths: list[Path], old: str, new: str, dry_run: bool = False) -> dict:
    old, new = old.rstrip("/") + "/", new.rstrip("/") + "/"
    if old == new:
        raise ValueError("--from and --to are the same")
    stats: dict[str, int] = {}
    for path in paths:
        if not path.is_file():
            say(f"Not found (skipped): {path}")
            continue
        db = sqlite3.connect(str(path), timeout=60)
        try:
            cols = _text_columns(db)
            with Progress(f"Paths in {path.name}", total=len(cols), unit="columns") as prog:
                for t, c in cols:
                    prog.set_extra(f"{t}.{c}")
                    n = db.execute(f'SELECT COUNT(*) FROM "{t}" WHERE instr("{c}", ?) > 0', (old,)).fetchone()[0]
                    if n:
                        stats[f"{path.name}: {t}.{c}"] = n
                        if not dry_run:
                            db.execute(f'UPDATE "{t}" SET "{c}" = replace("{c}", ?, ?) WHERE instr("{c}", ?) > 0',
                                       (old, new, old))
                    prog.update()
            if not dry_run:
                db.commit()
        finally:
            db.close()
    total = sum(stats.values())
    for k, v in sorted(stats.items()):
        say(f"  {k}: {v:,}")
    say(f"{'Would change' if dry_run else 'Changed'}: {total:,} value(s) from {old} to {new}")
    return {"changed": total, "by_column": stats}
