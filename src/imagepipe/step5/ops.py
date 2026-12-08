"""Step 5 file operations (0.14.0, #11): keeping the chosen image after enhancement, and the final write.

Keeping the enhanced image: a checked copy of it gets the original's metadata (Orientation 1 - it is already
upright) and takes the original's place under the same name and ID; the original moves to
sorted/excluded/16-enhance-not-chosen. Keeping the original: the enhanced copy (Cur8's own temporary file) is
deleted. Keep both: the enhanced copy becomes a photo of its own with a new ID, next to the original. The original is
never changed.
"""

from __future__ import annotations

import csv
import fnmatch
import json
import os
import re
import shutil
import uuid
from pathlib import Path

from PIL import Image

from imagepipe import ids
from imagepipe.fspath import to_db
from imagepipe.phase2 import meta
from imagepipe.phase2.run import EXCLUDED_COLUMNS, excluded_name
from imagepipe.triage.apply import free_name, transfer

P5_SCHEMA = """
CREATE TABLE IF NOT EXISTS p5_batches (
    name     TEXT PRIMARY KEY,
    status   TEXT,          -- waiting (photos still waiting for you) | done
    done_at  TEXT
);
CREATE TABLE IF NOT EXISTS p5_files (
    file_id        INTEGER PRIMARY KEY,
    batch          TEXT,
    corrupt        REAL,     -- % of the picture damaged
    corrupt_why    TEXT,
    q_before       REAL,     -- quality 0-100 (MUSIQ + TOPIQ)
    q_after        REAL,
    face_sim       REAL,     -- lowest ArcFace similarity original vs enhanced (NULL: no faces)
    enhanced_path  TEXT,     -- the enhanced copy while it waits
    enh_steps      TEXT,
    enh_decision   TEXT,     -- enhanced | original | both | review | skipped | off
    enh_at         TEXT,
    desc           TEXT,     -- the AI description (Cur8's part of the caption)
    ai_new         TEXT,     -- JSON: the AI tags from the vision model
    ai_tags        TEXT,     -- JSON: keywords Cur8 added to the file (taken off again on a re-run)
    hier_added     TEXT,     -- JSON: People|/Families| tags Cur8 added
    aeye_old       TEXT,     -- A-Eye's description, kept here when replaced
    doc            INTEGER,
    accidental     INTEGER,
    quality_flag   TEXT,     -- blurry | accidental
    described_at   TEXT,
    faces_at       TEXT,
    final_at       TEXT,
    library_at     TEXT,
    note           TEXT
);
"""
ENHANCE_EXT = {"jpg", "jpeg", "png"}
MARKER = "ai/described"
NOT_CHOSEN = "16-enhance-not-chosen"


def schema(db) -> None:
    from imagepipe.step5 import faces

    db.executescript(P5_SCHEMA)
    faces.schema(db)


def p5row(db, file_id: int):
    return db.execute("SELECT * FROM p5_files WHERE file_id=?", (file_id,)).fetchone()


def p5set(db, file_id: int, **cols) -> None:
    db.execute("INSERT OR IGNORE INTO p5_files (file_id) VALUES (?)", (file_id,))
    if cols:
        db.execute(f"UPDATE p5_files SET {', '.join(f'{k}=?' for k in cols)} WHERE file_id=?",
                   (*cols.values(), file_id))


def enhance_dir(p, batch: str | None) -> Path:
    return p.tc.imagepipe_dir / "enhance" / (batch or "unbatched")


def _excluded_csv(p, f, dest: Path, reason: str) -> None:
    new = not p.excluded_csv.exists() or p.excluded_csv.stat().st_size == 0
    p.excluded_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(p.excluded_csv, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=EXCLUDED_COLUMNS)
        if new:
            w.writeheader()
        w.writerow({"pipeline_id": f["pipeline_id"], "original_path": f["current_path"], "excluded_path": str(dest),
                    "reason": reason, "keeper_pipeline_id": f["pipeline_id"], "similarity": "",
                    "width": f["width"] or "", "height": f["height"] or "", "size": f["size"] or "",
                    "timestamp": p.m.now()})


def _prepared(p, orig: Path, enhanced: Path, ident: str, new_ident: str | None = None) -> tuple[Path, int, int]:
    """A checked copy of the enhanced picture beside the original, carrying the original's metadata."""
    tmp = orig.with_name(f".ipe-{uuid.uuid4().hex[:8]}{orig.suffix}")
    shutil.copyfile(enhanced, tmp)
    with Image.open(tmp) as im:
        w, h = im.size
    args = ["-m", "-overwrite_original", "-tagsfromfile", str(orig), "-all:all", "-unsafe", "-Orientation#=1",
            f"-ExifImageWidth={w}", f"-ExifImageHeight={h}"]
    if new_ident:
        args.append(f"-XMP-dc:Identifier={new_ident}")
    out = meta._run(p.tools.w, args + [str(tmp)])
    try:
        if "1 image files updated" not in out:
            raise ValueError(f"exiftool: {out[:200]}")
        with Image.open(tmp) as im:
            im.load()
        back = p.tools.r.read(str(tmp), ("-XMP-dc:Identifier",))
        if str(back.get("Identifier") or "") != (new_ident or ident):
            raise ValueError("the ID didn't read back from the enhanced copy")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, w, h


def keep_choice(p, f, choice: str) -> str:
    """Do an enhancement choice for photo `f`: enhanced | original | both. Returns what was done."""
    r = p5row(p.m.db, f["id"])
    enh = Path(r["enhanced_path"]) if r and r["enhanced_path"] else None
    if choice == "original" or enh is None or not enh.is_file():
        if enh is not None:
            enh.unlink(missing_ok=True)
        p5set(p.m.db, f["id"], enhanced_path=None, enh_decision="original", enh_at=p.m.now())
        return "original kept; the enhanced copy was deleted" if enh else "original kept"
    orig = Path(f["current_path"])
    if choice == "enhanced":
        tmp, w, h = _prepared(p, orig, enh, f["pipeline_id"])
        dest_dir = p.excluded / NOT_CHOSEN
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = free_name(dest_dir / excluded_name(f["pipeline_id"], orig.name))
        try:
            transfer(str(orig), dest, None, p.tc.verify)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, orig)
        _excluded_csv(p, f, dest, f"{NOT_CHOSEN} (the enhanced picture was kept)")
        p.update(f["id"], width=w, height=h, sha256_written=meta.sha256_file(orig), orientation=1)
        p.m.event(p.run_id, f["id"], "step5", "enhanced-kept", f"original -> {dest}")
        enh.unlink(missing_ok=True)
        p5set(p.m.db, f["id"], enhanced_path=None, enh_decision="enhanced", enh_at=p.m.now())
        return f"enhanced kept; the original moved to excluded/{NOT_CHOSEN}"
    if choice == "both":
        new_id = ids.new_id()
        tmp, w, h = _prepared(p, orig, enh, f["pipeline_id"], new_ident=new_id)
        dest = free_name(orig.with_name(f"{new_id}{orig.suffix}"))
        os.replace(tmp, dest)
        cols = {k: f[k] for k in f.keys() if k not in ("id", "pipeline_id", "rel_path", "current_path", "width",
                                                         "height", "sha256", "sha256_written", "pixel_hash")}
        cols.update(pipeline_id=new_id, rel_path=f"{f['rel_path']}#enhanced-{new_id}", current_path=to_db(str(dest)),
                    width=w, height=h, sha256=meta.sha256_file(dest), id_source="new", derived_from=f["id"],
                    orientation=1)
        cur = p.m.db.execute(f"INSERT INTO files ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                             tuple(cols.values()))
        new_fid = cur.lastrowid
        a, b = sorted((f["id"], new_fid))
        p.m.db.execute("INSERT OR IGNORE INTO not_same (a_id, b_id, created_at) VALUES (?, ?, ?)", (a, b, p.m.now()))
        p5set(p.m.db, new_fid, batch=r["batch"], enh_decision="both", enh_at=p.m.now(), q_before=r["q_after"],
              corrupt=0.0)
        p.m.event(p.run_id, f["id"], "step5", "enhanced-both", f"enhanced copy kept as {new_id}")
        enh.unlink(missing_ok=True)
        p5set(p.m.db, f["id"], enhanced_path=None, enh_decision="both", enh_at=p.m.now())
        return f"both kept; the enhanced picture is {new_id}"
    raise ValueError(f"unknown enhancement choice '{choice}'")


# -- the final write ---------------------------------------------------------------------------------------
def is_aeye(s5, text: str) -> bool:
    return any(re.search(pat, text or "") for pat in s5.aeye_description_patterns)


def aeye_keyword(s5, k: str) -> bool:
    return any(fnmatch.fnmatch(k.lower(), pat.lower()) for pat in s5.aeye_keyword_patterns)


def split_caption(text: str) -> tuple[str, str, str]:
    """(your part, Cur8's AI part, Cur8's People part) of a caption Cur8 may have written before."""
    text = (text or "").strip()
    people = ""
    m = re.search(r"(?:^|\s\|\s)People: (.*)$", text)
    if m:
        people, text = m.group(1), text[:m.start()].strip()
    ai = ""
    if text.startswith("AI: "):
        ai, text = text[4:], ""
    else:
        i = text.find(" | AI: ")
        if i >= 0:
            ai, text = text[i + 7:], text[:i]
    return text.strip(), ai.strip(), people.strip()


def compose_caption(yours: str, desc: str, names: list[str]) -> str:
    parts = [x for x in (yours.strip(), f"AI: {desc}" if desc else "") if x]
    cap = " | ".join(parts)
    if names:
        cap = f"{cap} | People: {', '.join(names)}" if cap else f"People: {', '.join(names)}"
    return cap


def final_write(p, f, s5, with_faces: bool) -> str:
    """Description, tags, quality keyword, face areas, People/Families tags - one checked write."""
    from imagepipe.step5 import faces as fc

    db = p.m.db
    r = p5row(db, f["id"])
    path = Path(f["current_path"])
    raw = meta.is_raw(path)
    md = meta.read_meta(p.tools.r, path)
    cap = (md.get("captions") or [""])[0]
    yours, _old_ai, _old_people = split_caption(cap)
    aeye_old = r["aeye_old"]
    if yours and is_aeye(s5, yours):
        aeye_old, yours = yours, ""
    parts = fc.final_parts(db, f["id"], f["width"], f["height"], md.get("orientation") or 1) if with_faces else \
        {"regions": None, "names": [], "families": [], "had_faces": False}
    new_cap = compose_caption(yours, r["desc"] or "", parts["names"])
    old_ai = set(json.loads(r["ai_tags"] or "[]"))
    kws = [k for k in md.get("keywords") or [] if k not in old_ai and not (aeye_old and aeye_keyword(s5, k))
           and not k.startswith("stack/")]  # the stack keyword is written fresh each time (#34)
    add = list(json.loads(r["ai_new"] or "[]"))
    if r["desc"]:
        add.append(MARKER)
    if r["quality_flag"]:
        add.append(f"quality/{r['quality_flag']}")
    add += parts["families"]
    from imagepipe import stacks

    add += stacks.keywords_for(db, f["id"])  # stack/S000123 when its stack has 2+ photos in the flow (#34)
    added = [k for k in dict.fromkeys(add) if k not in kws]
    kws += added
    tags: dict = {"XMP-dc:Subject": kws}
    if not raw:
        tags["IPTC:Keywords"] = kws
    if new_cap != cap or cap:
        tags["XMP-dc:Description"] = new_cap
        if not raw:
            tags["IPTC:Caption-Abstract"] = new_cap
            tags["EXIF:ImageDescription"] = new_cap
    old_hier = json.loads(r["hier_added"] or "[]")
    hier = [f"People|{n}" for n in parts["names"]] + [f"Families|{x}" for x in parts["families"]]
    if old_hier:
        tags["XMP-lr:HierarchicalSubject-"] = old_hier
        tags["XMP-digiKam:TagsList-"] = [h.replace("|", "/") for h in old_hier]
    if hier:
        tags["XMP-lr:HierarchicalSubject+"] = hier
        tags["XMP-digiKam:TagsList+"] = [h.replace("|", "/") for h in hier]
    regions = parts["regions"] if with_faces and parts["had_faces"] else None
    if with_faces and parts["had_faces"] and not regions:
        tags["XMP-mwg-rs:RegionInfo"] = ""  # every face was ignored: no areas left
    ok, msg = meta.safe_write(p.tools, path, tags, ident=f["pipeline_id"] if not raw else None, regions_json=regions)
    if not ok and "0 image files updated" in msg and "unchanged" in msg:
        ok = True  # nothing to change: the file already says all of it (#18)
    if not ok:
        raise ValueError(f"final write failed: {msg}")
    p.update(f["id"], sha256_written=meta.sha256_file(path))
    p5set(db, f["id"], final_at=p.m.now(), ai_tags=json.dumps(sorted(set(added) | (old_ai & set(add)))),
          hier_added=json.dumps(hier), aeye_old=aeye_old)
    p.m.event(p.run_id, f["id"], "step5", "final-write",
              f"caption {'+AI' if r['desc'] else ''}{' +People' if parts['names'] else ''}; {len(added)} keyword(s)")
    return "written"
