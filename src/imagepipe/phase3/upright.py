"""Turning photos upright (0.15.0, #33).

At the start of Step 3 (before classify and the duplicate check, which compare pictures as you see them) every photo
is shown to the image model (cur8-ml) four ways round - as it is, and turned 90, 180 and 270 degrees clockwise -
and scored "upright photograph" against "sideways" and "upside down". When another way round scores clearly better:

- sure (score margin >= phase3.upright_auto_margin, or >= upright_review_margin and cur8-enhance finds faces only
  that way round) -> turned automatically;
- unsure (margin >= upright_review_margin) -> a "Turn upright?" Review card (Keep as it is / turn 90 / 180 / 270);
- otherwise nothing.

A photo is turned by setting its EXIF orientation (RAW: the .xmp sidecar) through phase2.meta.safe_write - no pixels
are re-saved, so it is easy to undo and every turn is recorded. Tools > Turn upright does the same for any folder in
the filestack, or for files by name.
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from imagepipe.phase3 import features as ft

LABELS = ["an upright photograph, the right way up",
          "a photograph turned on its side, rotated 90 degrees",
          "an upside-down photograph"]
TURNS = (0, 90, 180, 270)   # degrees clockwise to turn the picture as you see it now
# EXIF orientation as (mirrored, degrees clockwise the stored picture is turned when shown)
ORIENT = {1: (False, 0), 6: (False, 90), 3: (False, 180), 8: (False, 270),
          2: (True, 0), 7: (True, 90), 4: (True, 180), 5: (True, 270)}
CODE = {v: k for k, v in ORIENT.items()}


def new_orientation(code: int | None, turn: int) -> int:
    """The EXIF orientation after turning the picture as shown by `turn` degrees clockwise."""
    mirrored, deg = ORIENT.get(int(code or 1), (False, 0))
    return CODE[(mirrored, (deg + turn) % 360)]


def turned(im: Image.Image, turn: int) -> Image.Image:
    """The picture (as shown) turned `turn` degrees clockwise."""
    return im if turn == 0 else im.rotate(-turn, expand=True)


def judge_many(ml: ft.ML, images: list[Image.Image]) -> list[dict]:
    """For each picture (as shown): {turn, margin, scores}. turn 0 = it is upright already."""
    if not images:
        return []
    b64 = [ft.jpeg_b64(turned(im, t)) for im in images for t in TURNS]
    logits = ml.scores(b64, LABELS)
    out = []
    for i in range(len(images)):
        s = []
        for k in range(len(TURNS)):
            row = logits[i * len(TURNS) + k]
            s.append(float(row[0]) - max(float(row[1]), float(row[2])))
        best = max(range(len(TURNS)), key=lambda k: s[k])
        out.append({"turn": TURNS[best], "margin": round(s[best] - s[0], 2), "scores": [round(x, 2) for x in s]})
    return out


def faces_only_turned(enh, im: Image.Image, turn: int) -> bool:
    """cur8-enhance finds faces in the picture turned `turn` but none as it is: the turn is right."""
    import io

    def jpg(x):
        buf = io.BytesIO()
        x.convert("RGB").save(buf, "JPEG", quality=90)
        return buf.getvalue()

    try:
        now = [f for f in enh.faces(jpg(im)) if (f.get("score") or 1) >= 0.6]
        then = [f for f in enh.faces(jpg(turned(im, turn))) if (f.get("score") or 1) >= 0.6]
    except Exception:  # noqa: BLE001 - faces are only a confirmation
        return False
    return bool(then) and not now


def decide(p3cfg, j: dict, faces_ok: bool = False) -> str:
    """'auto', 'review' or '' for one judge_many result."""
    if not j["turn"] or j["margin"] < p3cfg.upright_review_margin:
        return ""
    if j["margin"] >= p3cfg.upright_auto_margin or faces_ok:
        return "auto"
    return "review"


def turn_file(tools, path: str, turn: int, code: int | None, ident: str | None = None) -> tuple[bool, str, int]:
    """Set the orientation so the picture shows `turn` degrees further clockwise. (ok, message, new code)"""
    from imagepipe.phase2 import meta

    new = new_orientation(code, turn)
    raw = meta.is_raw(path)
    tag = "XMP-tiff:Orientation#" if raw else "EXIF:Orientation#"
    ok, msg = meta.safe_write(tools, Path(path), {tag: new}, ident=ident)
    return ok, msg, new


def turn_photo(p, f, turn: int, why: str) -> str:
    """Turn a photo in the flow (manifest row f) and record it. Raises ValueError when the write fails."""
    from imagepipe.phase2 import meta

    md = meta.read_meta(p.tools.r, f["current_path"]) or {}
    code = md.get("orientation") if isinstance(md.get("orientation"), int) and md.get("orientation") > 0 else 1
    ok, msg, new = turn_file(p.tools, f["current_path"], turn, code, ident=f["pipeline_id"])
    if not ok:
        raise ValueError(f"couldn't turn it: {msg}")
    try:
        p.m.db.execute("UPDATE files SET orientation=?, sha256_written=?, updated_at=? WHERE id=?",
                       (new, meta.sha256_file(f["current_path"]), p.m.now(), f["id"]))
    except OSError:
        pass
    p.m.db.execute("DELETE FROM p3_files WHERE file_id=?", (f["id"],))  # its picture changed: work it out again
    p.m.event(getattr(p, "run_id", None), f["id"], "upright", f"turned-{turn}",
              json.dumps({"orientation": [code, new], "why": why}))
    return f"turned {turn} degrees clockwise (orientation {code} -> {new})"


# -- Tools > Turn upright (by folder or by name) -----------------------------------------------------------
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif", ".webp"}


def _filestack(cfg) -> Path:
    if cfg.triage is None:
        raise ValueError("Turn upright needs the filestack (Settings > Triage)")
    return Path(cfg.triage.filestack).resolve()


def targets(cfg, folder: str = "", names=None) -> list[dict]:
    """The photos a Turn upright scan looks at: every image under `folder` (inside the filestack, sub-folders
    included), or the files `names` match (Tools > Files by name's search)."""
    out = []
    if folder:
        root = Path(folder).resolve()
        fs = _filestack(cfg)
        if root != fs and fs not in root.parents:
            raise ValueError(f"Only folders inside the filestack ({fs}) - sources are never written")
        if not root.is_dir():
            raise ValueError(f"No folder {root}")
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix.lower() in IMAGE_EXT and not p.name.startswith("."):
                out.append({"path": str(p)})
    else:
        from imagepipe.byname import find

        res = find(cfg, names or [])
        for h in res["found"]:
            if Path(h["path"]).suffix.lower() in IMAGE_EXT:
                out.append({"path": h["path"]})
    seen, uniq = set(), []
    for t in out:
        if t["path"] not in seen:
            seen.add(t["path"])
            uniq.append(t)
    return uniq


SCAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS upright_scan (
    id        INTEGER PRIMARY KEY,
    path      TEXT,
    turn      INTEGER,   -- what the model suggests (0 = upright already)
    margin    REAL,
    sure      TEXT,      -- auto | review | ''
    pick      INTEGER,   -- the turn chosen on the Tools tab (0 = leave it); starts as the suggestion when sure
    error     TEXT,
    scanned_at TEXT
);
"""


def scan(cfg, folder: str = "", names=None) -> dict:
    """Tools > Turn upright, step 1 (read-only): what the model suggests for each photo. The list replaces the last
    one (shown on the Tools tab). Runs in the GPU turn."""
    from imagepipe.manifest import Manifest
    from imagepipe.phase3.config import Phase3Config
    from imagepipe.progress import Progress
    from imagepipe.step5.gpu import gpu_turn

    todo = targets(cfg, folder, names)
    p3 = cfg.phase3 or Phase3Config()
    tools = cfg.tools
    ml = ft.ML(tools.ml.url if tools and tools.ml else "")
    from imagepipe.step5 import client as ecl

    enh = ecl.Enhance(tools.enhance.url) if tools and tools.enhance and tools.enhance.url else None
    m = Manifest(cfg.manifest, cfg.tz)
    try:
        m.db.executescript(SCAN_SCHEMA)
        m.db.execute("DELETE FROM upright_scan")
        m.db.commit()
        print(f"Turn upright - looking at {len(todo):,} photo(s){' in ' + folder if folder else ''}", flush=True)
        stats = {"looked": 0, "turn": 0, "unsure": 0, "errors": 0}
        with gpu_turn(cfg, "Turn upright (look)"), \
                Progress("Turn upright - looking", total=len(todo), unit="photos") as prog:
            step = max(1, p3.ml_batch // len(TURNS))
            for i in range(0, len(todo), step):
                chunk = todo[i:i + step]
                ims, ok = [], []
                for t in chunk:
                    try:
                        ims.append(ft.load(t["path"], 384))
                        ok.append(t)
                    except Exception as exc:  # noqa: BLE001 - one bad file never stops the scan
                        m.db.execute("INSERT INTO upright_scan (path, turn, margin, sure, error, scanned_at) "
                                     "VALUES (?, 0, 0, '', ?, ?)", (t["path"], str(exc)[:200], m.now()))
                        stats["errors"] += 1
                for t, im, j in zip(ok, ims, judge_many(ml, ims)):
                    faces = enh is not None and j["turn"] and j["margin"] >= p3.upright_review_margin and \
                        faces_only_turned(enh, im, j["turn"])
                    sure = decide(p3, j, faces)
                    m.db.execute("INSERT INTO upright_scan (path, turn, margin, sure, pick, scanned_at) "
                                 "VALUES (?, ?, ?, ?, ?, ?)", (t["path"], j["turn"] if sure else 0, j["margin"], sure,
                                                               j["turn"] if sure == "auto" else 0, m.now()))
                    stats["turn" if sure == "auto" else "unsure" if sure else "looked"] += 1
                m.db.commit()
                prog.update(len(chunk))
            if enh is not None:
                enh.unload()
        stats["looked"] += stats["turn"] + stats["unsure"]
        print(f"Looked at {stats['looked']:,}: {stats['turn']:,} to turn, {stats['unsure']:,} unsure, "
              f"{stats['errors']:,} couldn't be read. Tick and turn them on the Tools tab.", flush=True)
        return {"status": "finished", **stats}
    finally:
        m.close()


def set_picks(cfg, picks: dict) -> int:
    """Tools tab: {scan row id: turn (0 = leave it, 90/180/270)} saved on the list."""
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        m.db.executescript(SCAN_SCHEMA)
        n = 0
        for k, v in (picks or {}).items():
            if int(v) not in TURNS:
                raise ValueError("A turn is 0, 90, 180 or 270 degrees")
            n += m.db.execute("UPDATE upright_scan SET pick=? WHERE id=?", (int(v), int(k))).rowcount
        m.db.commit()
        return n
    finally:
        m.close()


def turn_picked(cfg) -> dict:
    """Turn every photo on the last Turn upright list that has a turn picked."""
    items = [{"path": r["path"], "turn": r["pick"]} for r in scan_list(cfg) if r.get("pick")]
    if not items:
        print("Nothing picked to turn on the Turn upright list.", flush=True)
        return {"status": "finished", "turned": 0, "failed": []}
    return turn_many(cfg, items)


def scan_list(cfg) -> list[dict]:
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        m.db.executescript(SCAN_SCHEMA)
        return [dict(r) for r in m.db.execute("SELECT * FROM upright_scan ORDER BY (pick = 0), (turn = 0), path")]
    finally:
        m.close()


def turn_many(cfg, items: list[dict]) -> dict:
    """Tools > Turn upright, step 2: items [{path, turn}] (turn 90/180/270 clockwise from how it shows now).
    A photo in the flow is recorded in the manifest; a sorted file's SHA-256 is updated in the triage database."""
    from imagepipe.phase2 import meta
    from imagepipe.phase3.run import review_actor
    from imagepipe.progress import Progress

    fs = _filestack(cfg)
    for it in items:
        if int(it.get("turn") or 0) not in (90, 180, 270):
            raise ValueError("A turn is 90, 180 or 270 degrees")
        rp = Path(str(it.get("path") or "")).resolve()
        if fs not in rp.parents:
            raise ValueError(f"{rp} isn't inside the filestack")
    p = review_actor(cfg)
    p.run_id = p.m.start_run("turn-upright", None)
    t = None
    if Path(cfg.triage.database).is_file():
        from imagepipe.triage import db as tdb

        t = tdb.TriageDB(cfg.triage.database, cfg.tz, cfg.triage.reports_dir / "actions.csv")
    done, failed = 0, []
    try:
        with Progress("Turn upright", total=len(items), unit="photos") as prog:
            for it in items:
                path, turn = str(it["path"]), int(it["turn"])
                prog.update(extra=Path(path).name)
                try:
                    f = p.m.db.execute("SELECT * FROM files WHERE current_path=?", (path,)).fetchone()
                    if f is not None:
                        msg = turn_photo(p, f, turn, "Tools > Turn upright")
                    else:
                        md = meta.read_meta(p.tools.r, path) or {}
                        code = md.get("orientation") if isinstance(md.get("orientation"), int) and \
                            md.get("orientation") > 0 else 1
                        ok, msg, _new = turn_file(p.tools, path, turn, code)
                        if not ok:
                            raise ValueError(msg)
                        if t is not None:
                            r = t.db.execute("SELECT * FROM files WHERE dest_path=?", (path,)).fetchone()
                            sha = meta.sha256_file(path)
                            if r is not None:
                                t.db.execute("UPDATE files SET sha256=? WHERE id=?", (sha, r["id"]))
                            t.action(None, r, "turned-upright", path, path, rule="turn-upright", sha_before=None,
                                     sha_after=sha, detail=f"turned {turn} degrees clockwise ({msg})"[:300])
                            t.db.commit()
                    p.m.db.execute("DELETE FROM upright_scan WHERE path=?", (path,))
                    p.m.db.commit()
                    done += 1
                except Exception as exc:  # noqa: BLE001 - one bad file never stops the run
                    p.m.db.rollback()
                    failed.append({"path": path, "why": str(exc)[:300]})
        print(f"Turned {done:,}; couldn't turn {len(failed):,}", flush=True)
        for x in failed[:50]:
            print(f"  {x['path']}: {x['why']}", flush=True)
        p.m.finish_run(p.run_id, "finished", {"turned": done, "failed": len(failed)})
        return {"status": "finished", "turned": done, "failed": failed}
    finally:
        p.close()
        if t is not None:
            t.close()
