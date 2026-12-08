"""Stacks (0.15.0, #34): similar photos you kept, linked for later review and grouping.

Whenever two or more pictures from one Review card are kept (Keep all, Keep both, several kept in a group, or
"Not the same photo" on the Conflicts tab) Cur8 records the pairs in `not_same` (so they are never matched as
duplicates again). Every such pair now also links the two photos into one stack: A+B on one card and B+C on another
make one stack A, B, C.

- Step 5's final write adds the keyword `stack/S<number>` to each photo of a stack that still has two or more
  photos in the flow (moved or excluded photos are left out).
- Review tab > Stacks: each open stack as a card (Keep | Merge | Move per picture); Process stacks does what was
  chosen; Done takes a stack off the list; an album name can be noted for the library step (stage 12).
- `cur8 stacks backfill`: builds stacks from every decision made before 0.15.0 and writes the keyword into photos
  Step 5 has already written.
"""

from __future__ import annotations

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS stacks (
    id         INTEGER PRIMARY KEY,
    status     TEXT DEFAULT 'open',   -- open | done | closed (fewer than two photos left)
    album      TEXT,                  -- an album name noted for the library step (stage 12)
    created_at TEXT,
    done_at    TEXT
);
CREATE TABLE IF NOT EXISTS stack_members (
    file_id   INTEGER PRIMARY KEY,
    stack_id  INTEGER,
    choice    TEXT,                   -- keep | merge | move:<endpoint> (Stacks view; done by Process stacks)
    added_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_stack_members_stack ON stack_members (stack_id);
"""
GONE = ("excluded", "moved-out", "missing")


def schema(db) -> None:
    db.executescript(SCHEMA)


def label(stack_id: int) -> str:
    return f"S{int(stack_id):06d}"


def keyword(stack_id: int) -> str:
    return f"stack/{label(stack_id)}"


def link(db, ids, now: str) -> int | None:
    """Put these photos into one stack (joining any stacks they are in already). Returns the stack id."""
    schema(db)
    ids = sorted({int(i) for i in ids if i})
    if len(ids) < 2:
        return None
    have = sorted({r[0] for r in db.execute(
        f"SELECT stack_id FROM stack_members WHERE file_id IN ({','.join('?' * len(ids))})", ids)})
    if have:
        sid = have[0]
        for other in have[1:]:  # join stacks
            db.execute("UPDATE stack_members SET stack_id=? WHERE stack_id=?", (sid, other))
            db.execute("UPDATE stacks SET status='closed', done_at=? WHERE id=?", (now, other))
        db.execute("UPDATE stacks SET status='open', done_at=NULL WHERE id=? AND status='closed'", (sid,))
    else:
        sid = db.execute("INSERT INTO stacks (status, created_at) VALUES ('open', ?)", (now,)).lastrowid
    for f in ids:
        db.execute("INSERT INTO stack_members (file_id, stack_id, added_at) VALUES (?, ?, ?) ON CONFLICT(file_id) "
                   "DO UPDATE SET stack_id=excluded.stack_id", (f, sid, now))
    return sid


def live_members(db, sid: int) -> list:
    schema(db)
    return db.execute("SELECT f.*, s.choice AS stack_choice FROM stack_members s JOIN files f ON f.id = s.file_id "
                      f"WHERE s.stack_id=? AND f.status NOT IN ({','.join('?' * len(GONE))}) ORDER BY f.id",
                      (sid, *GONE)).fetchall()


def keywords_for(db, file_id: int) -> list[str]:
    """The stack keyword for a photo whose stack still has two or more photos in the flow."""
    schema(db)
    r = db.execute("SELECT stack_id FROM stack_members WHERE file_id=?", (file_id,)).fetchone()
    if r is None or len(live_members(db, r[0])) < 2:
        return []
    return [keyword(r[0])]


# -- the back-fill (cur8 stacks backfill) --------------------------------------------------------------------
def backfill(cfg) -> dict:
    """Stacks from every pair already recorded as different photos (not_same), then the keyword written into the
    photos Step 5 has already written. One bad photo never stops it; live progress on every phase."""
    from imagepipe.phase3.run import review_actor
    from imagepipe.progress import Progress

    p = review_actor(cfg)
    p.run_id = p.m.start_run("stacks-backfill", None)
    db = p.m.db
    schema(db)
    stats = {"pairs": 0, "stacks": 0, "photos": 0, "written": 0, "failed": 0}
    try:
        pairs = db.execute("SELECT a_id, b_id FROM not_same").fetchall()
        stats["pairs"] = len(pairs)
        print(f"Stacks back-fill: {len(pairs):,} pair(s) recorded as different photos", flush=True)
        with Progress("Stacks - linking pairs", total=len(pairs), unit="pairs") as prog:
            for i, (a, b) in enumerate(pairs, 1):
                link(db, (a, b), p.m.now())
                prog.update()
                if i % 500 == 0:
                    db.commit()
        db.commit()
        sids = [r[0] for r in db.execute("SELECT id FROM stacks WHERE status='open'")]
        live = {}
        for sid in sids:
            members = live_members(db, sid)
            if len(members) < 2:
                db.execute("UPDATE stacks SET status='closed', done_at=? WHERE id=?", (p.m.now(), sid))
            else:
                live[sid] = members
        db.commit()
        stats["stacks"] = len(live)
        stats["photos"] = sum(len(v) for v in live.values())
        print(f"Stacks: {stats['stacks']:,} with two or more photos still in the flow ({stats['photos']:,} photos)",
              flush=True)
        have_p5 = "p5_files" in {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        todo = []
        if have_p5:
            for sid, members in live.items():
                for f in members:
                    r = db.execute("SELECT final_at, ai_tags FROM p5_files WHERE file_id=?", (f["id"],)).fetchone()
                    if r is not None and r[0]:
                        todo.append((sid, f, r[1]))
        print(f"Photos Step 5 has already written: {len(todo):,} get the keyword now; the rest get it at their final "
              "write", flush=True)
        with Progress("Stacks - writing the keyword", total=len(todo), unit="photos") as prog:
            for sid, f, ai in todo:
                prog.update(extra=f["pipeline_id"] or "")
                try:
                    write_keyword(p, f, sid, ai)
                    stats["written"] += 1
                except Exception as exc:  # noqa: BLE001 - one bad photo never stops the run
                    stats["failed"] += 1
                    p.m.event(p.run_id, f["id"], "stacks", "error", str(exc)[:300])
                db.commit()
        _report(cfg, live)
        p.m.finish_run(p.run_id, "finished", stats)
        print(f"Done: {stats['stacks']:,} stack(s); keyword written into {stats['written']:,} photo(s), "
              f"{stats['failed']:,} couldn't be written (Logs tab)", flush=True)
        return {"status": "finished", **stats}
    finally:
        p.close()


def write_keyword(p, f, sid: int, ai_tags_json: str | None = None) -> None:
    """stack/<label> into one photo (any other stack/ keyword taken off), tracked as a keyword Cur8 added."""
    from pathlib import Path

    from imagepipe.phase2 import meta

    path = Path(f["current_path"])
    raw = meta.is_raw(path)
    md = meta.read_meta(p.tools.r, path) or {}
    kw = keyword(sid)
    old = [k for k in md.get("keywords") or [] if k.startswith("stack/") and k != kw]
    if kw in (md.get("keywords") or []) and not old:
        return
    tags = {"XMP-dc:Subject-": old + [kw], "XMP-dc:Subject+": [kw]}
    if not raw:
        tags.update({"IPTC:Keywords-": old + [kw], "IPTC:Keywords+": [kw]})
    ok, msg = meta.safe_write(p.tools, path, tags, ident=f["pipeline_id"] if not raw else None)
    if not ok and not ("0 image files updated" in msg and "unchanged" in msg):
        raise ValueError(f"couldn't write {kw}: {msg}")
    p.m.db.execute("UPDATE files SET sha256_written=? WHERE id=?", (meta.sha256_file(path), f["id"]))
    added = set(json.loads(ai_tags_json or "[]")) - set(old)
    added.add(kw)
    p.m.db.execute("UPDATE p5_files SET ai_tags=? WHERE file_id=?", (json.dumps(sorted(added)), f["id"]))
    p.m.event(p.run_id, f["id"], "stacks", "keyword", kw)


def _report(cfg, live: dict) -> None:
    import csv
    from datetime import datetime

    out = cfg.reports_dir / "stacks"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"stacks-backfill-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["stack", "pipeline_id", "file"])
        for sid, members in sorted(live.items()):
            for f in members:
                w.writerow([label(sid), f["pipeline_id"], f["current_path"]])
    print(f"Report: {path}", flush=True)


# -- the Stacks view ----------------------------------------------------------------------------------------
def listing(db, status: str = "open", offset: int = 0, limit: int = 25) -> dict:
    schema(db)
    sids = [r[0] for r in db.execute("SELECT id FROM stacks WHERE status=? ORDER BY id", (status,))]
    items = []
    for sid in sids:
        members = live_members(db, sid)
        if len(members) < 2:
            continue
        items.append((sid, members))
    out = []
    for sid, members in items[offset:offset + limit]:
        a = db.execute("SELECT album FROM stacks WHERE id=?", (sid,)).fetchone()
        out.append({"id": sid, "label": label(sid), "album": a[0] if a else None,
                    "photos": [{"id": f["id"], "pipeline_id": f["pipeline_id"], "width": f["width"],
                                "height": f["height"], "category": f["category"], "choice": f["stack_choice"],
                                "batch": f["batch"]} for f in members]})
    return {"items": out, "total": len(items)}


def act(cfg, body: dict) -> dict:
    """Stacks view clicks, saved straight away (nothing moves until Process stacks): choices {file id: keep | merge |
    move:<endpoint> | ''}, album name, done."""
    from imagepipe import moving as mv
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        schema(m.db)
        sid = int(body.get("stack") or 0)
        if m.db.execute("SELECT 1 FROM stacks WHERE id=?", (sid,)).fetchone() is None:
            raise ValueError(f"No stack {sid}")
        ids = {r[0] for r in m.db.execute("SELECT file_id FROM stack_members WHERE stack_id=?", (sid,))}
        keys = mv.move_keys(cfg)
        for k, v in (body.get("choices") or {}).items():
            v = str(v or "")
            if int(k) not in ids:
                raise ValueError(f"photo {k} isn't in stack {sid}")
            if v and v not in ("keep", "merge") and not (v.startswith("move:") and v[5:] in keys):
                raise ValueError(f"'{v}' isn't a choice for a stack photo")
            m.db.execute("UPDATE stack_members SET choice=? WHERE file_id=?", (v or None, int(k)))
        if "album" in body:
            m.db.execute("UPDATE stacks SET album=? WHERE id=?", (str(body.get("album") or "").strip()[:200] or None, sid))
        if body.get("done") is not None:
            m.db.execute("UPDATE stacks SET status=?, done_at=? WHERE id=?",
                         ("done" if body["done"] else "open", m.now() if body["done"] else None, sid))
        m.db.commit()
        return {"ok": True}
    finally:
        m.close()


def process(cfg) -> dict:
    """Process stacks: every open stack with a merge or move picked. Merged photos go into the first kept one (its
    metadata merged in, then to excluded/08-size-dup); moved ones go on their own. Needs at least one kept photo
    to merge into. A stack left with fewer than two photos closes."""
    from imagepipe import moving as mv
    from imagepipe.phase2 import meta
    from imagepipe.phase3.run import review_actor
    from imagepipe.progress import Progress

    p = review_actor(cfg)
    p.run_id = p.m.start_run("stacks-process", None)
    db = p.m.db
    schema(db)
    done = failed = 0
    try:
        sids = [r[0] for r in db.execute(
            "SELECT DISTINCT s.stack_id FROM stack_members s JOIN stacks k ON k.id = s.stack_id WHERE k.status='open' "
            "AND (s.choice = 'merge' OR s.choice LIKE 'move:%')")]
        with Progress("Process stacks", total=len(sids), unit="stacks") as prog:
            for sid in sids:
                prog.update(extra=label(sid))
                members = live_members(db, sid)
                kept = [f for f in members if (f["stack_choice"] or "keep") == "keep"]
                try:
                    for f in members:
                        c = f["stack_choice"] or ""
                        if c.startswith("move:"):
                            mv.move_photo(p, p.row(f["id"]), c[5:], f"moved from stack {label(sid)}")
                        elif c == "merge":
                            if not kept:
                                raise ValueError("keep at least one photo to merge into")
                            k = p.row(kept[0]["id"])
                            lo = p.row(f["id"])
                            a, b = sorted((k["id"], lo["id"]))
                            db.execute("DELETE FROM not_same WHERE a_id=? AND b_id=?", (a, b))
                            p.apply_duplicate(k, meta.read_meta(p.tools.r, k["current_path"]), lo,
                                              meta.read_meta(p.tools.r, lo["current_path"]), 0.0)
                        db.execute("UPDATE stack_members SET choice=NULL WHERE file_id=?", (f["id"],))
                    if len(live_members(db, sid)) < 2:
                        db.execute("UPDATE stacks SET status='closed', done_at=? WHERE id=?", (p.m.now(), sid))
                    db.commit()
                    done += 1
                except Exception as exc:  # noqa: BLE001 - one stack never stops the run
                    db.rollback()
                    failed += 1
                    print(f"  {label(sid)}: {exc}", flush=True)
        print(f"Stacks processed: {done:,}; couldn't be done: {failed:,} (they keep their choices)", flush=True)
        p.m.finish_run(p.run_id, "finished", {"done": done, "failed": failed})
        return {"status": "finished", "done": done, "failed": failed}
    finally:
        p.close()
