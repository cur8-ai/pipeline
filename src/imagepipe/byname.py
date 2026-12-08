"""Tools tab, by image name (0.14.0): Send to ScanSplitter (#12) and Move files (#13).

A name can be a file's current name (e.g. IP1M8K3J949DKVQYBC.jpg), the pipeline ID alone, or the original name
(the name it had before triage / the PhotoPrism export). Cur8 looks in the flow (the manifest: Step 2 to Step 5
batches, waiting cards, excluded folders) and in sorted/ (the triage database), and says where each one is now.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from imagepipe.fspath import to_db
from imagepipe.manifest import Manifest

IN_FLOW = ("waiting", "processing", "processed", "pending-conflict", "held", "error")
MAX_NAMES = 500


def say(msg: str) -> None:
    print(msg, flush=True)


def clean_names(text_or_list) -> list[str]:
    raw = text_or_list.splitlines() if isinstance(text_or_list, str) else list(text_or_list or [])
    out = []
    for n in raw:
        n = os.path.basename(str(n).strip().strip('"'))
        if n and n not in out:
            out.append(n)
    if len(out) > MAX_NAMES:
        raise ValueError(f"At most {MAX_NAMES} names at a time")
    return out


def _tables(db) -> set[str]:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _flow_row(db, f, name: str, tables: set[str]) -> dict:
    st = f["status"] or ""
    waits = []
    if "reviews" in tables:
        k = db.execute("SELECT COUNT(*) FROM reviews WHERE status='pending' AND (file_id=? OR other_id=?)",
                       (f["id"], f["id"])).fetchone()[0]
        if k:
            waits.append(f"{k} Review card(s)")
    if "conflicts" in tables:
        k = db.execute("SELECT COUNT(*) FROM conflicts WHERE status='pending' AND file_id=?", (f["id"],)).fetchone()[0]
        if k:
            waits.append(f"{k} Conflicts card(s)")
    if "p5_faces" in tables:
        k = db.execute("SELECT COUNT(*) FROM p5_faces WHERE state='pending' AND file_id=?", (f["id"],)).fetchone()[0]
        if k:
            waits.append(f"{k} face(s) on the People tab")
    if st == "excluded":
        where = f"excluded ({(f['excluded_reason'] or '?').split(':')[0]})"
    elif st == "moved-out":
        where = "moved out of the flow"
    else:
        where = f"in the flow - {st}" + (f", batch {f['batch']}" if f["batch"] else "")
    return {"name": name, "kind": "flow", "id": f["id"], "pipeline_id": f["pipeline_id"],
            "path": f["current_path"] or "", "where": where, "in_flow": st in IN_FLOW or st == "splitting",
            "category": f["category"] or "images", "waits": ", ".join(waits), "status": st}


def find(cfg, names) -> dict:
    """{found: [entries], missing: [names]} - an entry per file a name matches (a name can match more than one)."""
    names = clean_names(names)
    found, missing, seen_paths = [], [], set()
    m = Manifest(cfg.manifest, cfg.tz)
    t = None
    try:
        tables = _tables(m.db)
        if cfg.triage is not None and Path(cfg.triage.database).is_file():
            from imagepipe.triage import db as tdb

            t = tdb.TriageDB(cfg.triage.database, cfg.tz, None)
        for name in names:
            hits = []
            stem = name.rsplit(".", 1)[0].upper() if "." in name else name.upper()
            q = ("SELECT * FROM files WHERE pipeline_id=? OR current_path LIKE ? OR id IN (SELECT file_id FROM copies "
                 "WHERE original_path LIKE ? OR original_path = ?) ORDER BY id")
            for f in m.db.execute(q, (stem, f"%/{name}", f"%/{name}", name)).fetchall():
                if f["status"] in ("missing", "catalogued") or not f["current_path"]:
                    continue
                hits.append(_flow_row(m.db, f, name, tables))
                seen_paths.add(f["current_path"])
            if t is not None:
                from imagepipe.triage import db as tdb
                from imagepipe.triage.manual import where_now

                for r in t.db.execute(
                        "SELECT * FROM files WHERE status=? AND companion_of IS NULL AND dest_path IS NOT NULL AND "
                        "(dest_path LIKE ? OR origin LIKE ? OR triage_id=?)",
                        (tdb.DONE, f"%/{name}", f"%/{name}", stem)).fetchall():
                    if r["dest_path"] in seen_paths or not os.path.lexists(r["dest_path"]):
                        continue  # in the flow now (the manifest knows it), or moved on
                    hits.append({"name": name, "kind": "sorted", "id": r["id"], "pipeline_id": r["triage_id"],
                                 "path": r["dest_path"], "where": f"sorted/{where_now(cfg.triage, r)}",
                                 "in_flow": False, "category": where_now(cfg.triage, r), "waits": "",
                                 "status": "sorted"})
            if hits:
                found += hits
            else:
                missing.append(name)
        return {"found": found, "missing": missing}
    finally:
        m.close()
        if t is not None:
            t.close()


# -- #13 Move files ---------------------------------------------------------------------------------
def move(cfg, items: list[dict]) -> dict:
    """items: [{kind: flow|sorted, id, dest: endpoint key}]. Flow files leave the flow (waiting cards close with a
    note); sorted files move like the Files tab does (sub-folders kept, companions follow). Returns counts and
    what couldn't be done."""
    from imagepipe import moving as mv

    keys = mv.move_keys(cfg)
    flow = [it for it in items if it.get("kind") == "flow"]
    sorted_ = [it for it in items if it.get("kind") == "sorted"]
    for it in items:
        if str(it.get("dest") or "") not in keys:
            raise ValueError(f"'{it.get('dest')}' isn't in the Move to list (Settings > Endpoints)")
    moved, failed, report = 0, [], []
    if flow:
        from imagepipe.phase3.run import review_actor

        p = review_actor(cfg)
        p.run_id = p.m.start_run("move-files", None)
        try:
            for it in flow:
                f = p.row(int(it["id"]))
                if f is None or not f["current_path"] or not Path(f["current_path"]).exists():
                    failed.append({"id": it["id"], "why": "not where the manifest says"})
                    continue
                try:
                    msg = mv.move_photo(p, f, it["dest"], "moved by Move files tool")
                    n = mv.close_waiting(p, f["id"], "moved by Move files tool")
                    p.m.db.commit()
                    moved += 1
                    report.append([f["pipeline_id"], f["current_path"], it["dest"], msg +
                                   (f"; {n} waiting card(s) closed" if n else "")])
                except (OSError, ValueError) as exc:
                    p.m.db.rollback()
                    failed.append({"id": it["id"], "why": f"{type(exc).__name__}: {exc}"})
            p.m.finish_run(p.run_id, "finished", {"moved": moved})
        finally:
            p.close()
    if sorted_:
        from imagepipe.triage import manual

        by_dest: dict[str, list[int]] = {}
        for it in sorted_:
            by_dest.setdefault(it["dest"], []).append(int(it["id"]))
        for key, ids_ in by_dest.items():
            kind, name = key.split("/", 1)
            dest = name if kind == "sorted" else key
            manual.dest_root(cfg.triage, dest).mkdir(parents=True, exist_ok=True)  # listed once it exists
            res = manual.move_files(cfg, ids_, dest)
            moved += res["moved"]
            failed += res["failed"] + [{"id": s["id"], "why": s["why"]} for s in res["skipped"]]
            report.append(["", f"{len(ids_)} sorted file(s)", key, f"{res['moved']} moved"])
    out_dir = cfg.reports_dir / "tools"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"move-files-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}.csv"
    import csv

    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["pipeline_id", "file", "moved to", "result"])
        w.writerows(report)
        w.writerows([["", f.get("path") or f.get("id"), "", f"failed: {f['why']}"] for f in failed])
    return {"moved": moved, "failed": failed, "report": str(path)}


# -- #12 Send to ScanSplitter -----------------------------------------------------------------------
def _manifest_row_for_sorted(p, path: Path, cat: str):
    """A sorted image not in the flow yet gets a manifest row (waiting, like Step 2's find would make), so it can
    be split like an album page; with no photos found it simply carries on to Step 2."""
    root = p.tc.bucket_dir(cat)
    rel = to_db(str(path.relative_to(root)))
    source = f"sorted/{cat}"
    row = p.m.db.execute("SELECT * FROM files WHERE source=? AND rel_path=?", (source, rel)).fetchone()
    if row is not None:
        return row
    st = path.stat()
    p.m.db.execute("INSERT INTO files (source, rel_path, size, mtime, ext, status, stage, current_path, category, "
                   "catalogued_at, updated_at) VALUES (?, ?, ?, ?, ?, 'waiting', 'found', ?, ?, ?, ?)",
                   (source, rel, st.st_size, st.st_mtime, path.suffix.lstrip(".").lower(), to_db(str(path)), cat,
                    p.m.now(), p.m.now()))
    return p.m.db.execute("SELECT * FROM files WHERE source=? AND rel_path=?", (source, rel)).fetchone()


def send_to_scansplitter(cfg, names) -> dict:
    """Send the named pictures to one new ScanSplitter project "Cur8 manual <date time>" (no dry run, #12). Then
    each is handled like an album page: 'splitting' until Fetch split photos brings its photos back."""
    from imagepipe.phase3.albums import Albums
    from imagepipe.phase3.run import review_actor
    from imagepipe.progress import Progress

    res = find(cfg, names)
    for n in res["missing"]:
        say(f"Not found: {n}")
    p = review_actor(cfg)
    p.run_id = p.m.start_run("send-to-scansplitter", None)
    ready, skipped = [], []
    try:
        for e in res["found"]:
            if e["kind"] == "flow":
                f = p.row(e["id"])
                if f["status"] in ("excluded", "moved-out", "splitting"):
                    skipped.append((e["name"], f"it is {e['where']}"))
                    continue
            else:
                cat = e["category"]
                if "/" in cat or cat not in (p.tc.categories or {}):
                    skipped.append((e["name"], f"it is in {e['where']} - only sorted categories can be sent"))
                    continue
                f = _manifest_row_for_sorted(p, Path(e["path"]), cat)
            ready.append(({"id": None, "batch": None}, f))
        p.m.db.commit()
        for n, why in skipped:
            say(f"Not sent: {n} - {why}")
        if not ready:
            say("Nothing to send.")
            return {"status": "finished", "sent": 0, "failed": 0, "missing": res["missing"], "skipped": len(skipped)}
        a = Albums(p)
        stamp = datetime.now(cfg.tz)
        key = f"manual-{stamp:%Y%m%d-%H%M%S}"
        a.project_for(key, name=f"Cur8 manual {stamp:%Y-%m-%d %H:%M:%S}")
        items = [({"id": None, "batch": key}, f) for _rv, f in ready]
        results: list = []
        with Progress("Pictures to ScanSplitter", total=len(items), unit="pictures") as prog:
            a.send(items, prog, results)
        ok = sum(1 for _r, good, _m in results if good)
        for (_rv, f), (_id, good, msg) in zip(items, results):
            say(f"  {Path(f['current_path']).name}: {msg}")
        p.m.finish_run(p.run_id, "finished", {"sent": ok})
        say(f"Sent {ok:,} of {len(items):,}. Approved pages come back with Fetch split photos (Run tab).")
        return {"status": "finished", "sent": ok, "failed": len(items) - ok, "missing": res["missing"],
                "skipped": len(skipped)}
    finally:
        p.close()
