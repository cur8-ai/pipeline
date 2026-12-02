"""The Status tab and the saved status report (#141).

`build(cfg)` gathers, read-only, where everything stands: the whole journey, every step (processed, ready, in
progress, waiting on you, where files ended up - in total and since the last saved report - errors, last run and
time left), the services (used for, files done, errors, confidence spread, how often you agreed), other file types
and free space. `save(cfg)` writes it as status-<time>.md and .csv under <reports_dir>/status/ (shown on the Logs
tab) and remembers the counts, so the next report can say what changed since. Nothing here changes any file.
Every part is gathered on its own: one that can't be read shows "not available" and the rest still shows.
"""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from imagepipe import __version__
from imagepipe.progress import fmt_bytes

BANDS = ((0, 60, "under 60%"), (60, 80, "60-80%"), (80, 90, "80-90%"), (90, 101, "90%+"))
P2_REASONS = ("01-exact-dup", "02-pixel-dup", "10-corrupt", "17-write-failed")


def _ro(path) -> sqlite3.Connection | None:
    try:
        if not Path(path).is_file():
            return None
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        return db
    except sqlite3.Error:
        return None


def _tables(db) -> set:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _cols(db, table: str) -> set:
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _last_run(db, modes: tuple[str, ...]) -> dict | None:
    if db is None or "runs" not in _tables(db):
        return None
    r = db.execute(f"SELECT * FROM runs WHERE mode IN ({','.join('?' * len(modes))}) ORDER BY id DESC LIMIT 1",
                   modes).fetchone()
    if r is None:
        return None
    out = {"started": r["started_at"], "finished": r["finished_at"], "status": r["status"], "rate": None}
    try:
        a = datetime.fromisoformat(r["started_at"])
        b = datetime.fromisoformat(r["finished_at"]) if r["finished_at"] else None
        secs = (b - a).total_seconds() if b else None
        out["seconds"] = secs
        if secs and "events" in _tables(db):
            n = db.execute("SELECT COUNT(DISTINCT file_id) FROM events WHERE run_id=?", (r["id"],)).fetchone()[0]
            out["rate"] = n / secs if n and secs > 0 else None
    except (ValueError, TypeError):
        pass
    return out


def _fmt_secs(s: float | None) -> str:
    if not s:
        return ""
    s = int(s)
    return f"{s // 3600}h {s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"


def _step(name: str, sub: str, **kw) -> dict:
    base = {"name": name, "sub": sub, "built": True, "processed": None, "ready": None, "in_progress": {},
            "waiting": {}, "ended": {}, "errors": 0, "error_reasons": [], "last_run": None, "time_left": None}
    base.update(kw)
    return base


def _time_left(ready, run) -> float | None:
    if not ready or not run or not run.get("rate"):
        return None
    return ready / run["rate"]


# -- steps ---------------------------------------------------------------------------------------------------
def _triage(cfg) -> list[dict]:
    if cfg.triage is None:
        return []
    db = _ro(cfg.triage.database)
    if db is None:
        return [_step("Triage", "scan, plan, apply", available=False)]
    try:
        st = dict(db.execute("SELECT status, COUNT(*) FROM files GROUP BY status").fetchall())
        ended = {f"sorted to {b}": n for b, n in db.execute(
            "SELECT bucket, COUNT(*) FROM files WHERE status='done' GROUP BY bucket ORDER BY bucket")}
        errs = db.execute("SELECT COALESCE(catalogue_error, 'error'), COUNT(*) AS n FROM files WHERE status='error' "
                          "GROUP BY 1 ORDER BY n DESC LIMIT 3").fetchall()
        ready = sum(int(st.get(k) or 0) for k in ("catalogued", "planned", "changed"))
        run = _last_run(db, ("triage-apply", "triage-plan", "triage-scan"))
        out = [_step("Triage", "scan, plan, apply", processed=int(st.get("done") or 0), ready=ready,
                     in_progress={"to plan": int(st.get("catalogued") or 0), "planned": int(st.get("planned") or 0)},
                     ended=ended, errors=int(st.get("error") or 0), error_reasons=[(r[0][:120], r[1]) for r in errs],
                     last_run=run, time_left=_time_left(ready, run))]
        if "pdf_checks" in _tables(db):
            pc = db.execute("SELECT verdict, state, COUNT(*) FROM pdf_checks GROUP BY verdict, state").fetchall()
            done = sum(n for v, s, n in pc if s == "done")
            wait = sum(n for v, s, n in pc if s in ("waiting-review", "checking"))
            ended = {}
            for v, s, n in pc:
                if s == "done":
                    label = {"document": "stayed documents", "photo-pages": "split into photos",
                             "uncertain": "quarantine/pdf-uncertain"}.get(v or "", v or "other")
                    ended[label] = ended.get(label, 0) + n
            out.append(_step("PDFs / ScanSplitter", "album pages, photo PDFs", processed=done, ready=None,
                             waiting={"PDF projects in ScanSplitter": wait} if wait else {}, ended=ended,
                             errors=sum(n for v, s, n in pc if s == "error"),
                             last_run=_last_run(db, ("pdf-check",))))
        return out
    except sqlite3.Error as exc:
        return [_step("Triage", "scan, plan, apply", available=False, note=str(exc))]
    finally:
        db.close()


def _ready_n(db) -> dict:
    """The Run tab's ready numbers (#139), read here too so the command line shows the same."""
    t, out = _tables(db), {}
    if "files" in t:
        out["phase2"] = db.execute("SELECT COUNT(*) FROM files WHERE status='waiting'").fetchone()[0]
    if "batches" in t:
        if "p3_batches" in t:
            out["phase3"] = db.execute("SELECT COALESCE(SUM(b.files), 0) FROM batches b LEFT JOIN p3_batches p ON "
                                       "p.name=b.name WHERE b.status='processed' AND COALESCE(p.status, '') != 'done'"
                                       ).fetchone()[0]
            q = ("LEFT JOIN p4_batches q ON q.name=p.name WHERE p.status='done' AND COALESCE(q.status, '') != 'done'"
                 if "p4_batches" in t else "WHERE p.status='done'")
            out["phase4"] = db.execute("SELECT COALESCE(SUM((SELECT COUNT(*) FROM files f WHERE f.batch=p.name AND "
                                       "f.status IN ('processed', 'pending-conflict'))), 0) FROM p3_batches p " + q
                                       ).fetchone()[0]
        else:
            out["phase3"] = db.execute("SELECT COALESCE(SUM(files), 0) FROM batches WHERE status='processed'"
                                       ).fetchone()[0]
    return out


def _pipeline(cfg) -> list[dict]:
    db = _ro(cfg.manifest)
    names = [("PhotoPrism export", "feeds Fingerprinting"), ("Step 2 Fingerprinting", "IDs, fingerprints, exact copies"),
             ("Step 3 Cleanup", "screenshots, memes, near-copies, RAW"), ("Step 4 Enrich", "dates and places")]
    if db is None:
        return [_step(n, s, available=False) for n, s in names]
    try:
        t = _tables(db)
        out = []
        if "pp_export" in t:
            pp = dict(db.execute("SELECT status, COUNT(*) FROM pp_export GROUP BY status").fetchall())
            out.append(_step(*names[0], processed=int(pp.get("done") or 0), errors=int(pp.get("error") or 0),
                             ended={"copied to Fingerprinting": int(pp.get("done") or 0)}))
        if "batches" not in t:
            return out
        pipe = "(source LIKE 'sorted/%' OR source LIKE 'intake/%')"
        fs = dict(db.execute(f"SELECT status, COUNT(*) FROM files WHERE {pipe} GROUP BY status").fetchall())
        stages = dict(db.execute(f"SELECT stage, COUNT(*) FROM files WHERE {pipe} AND status='processing' "
                                 "GROUP BY stage").fetchall())
        reasons = {}
        for r, n in db.execute(f"SELECT excluded_reason, COUNT(*) FROM files WHERE {pipe} AND status='excluded' "
                               "GROUP BY excluded_reason"):
            key = (r or "excluded").split(":")[0].strip()
            reasons[key] = reasons.get(key, 0) + n
        conflicts = dict(db.execute("SELECT field, COUNT(*) FROM conflicts WHERE status='pending' GROUP BY field")
                         .fetchall()) if "conflicts" in t else {}
        p2_ex = {f"excluded/{k}": v for k, v in reasons.items() if k in P2_REASONS}
        done2 = sum(int(fs.get(k) or 0) for k in ("processed", "pending-conflict", "held")) + sum(p2_ex.values())
        r2 = _last_run(db, ("phase2",))
        n = _ready_n(db)
        errs = db.execute("SELECT e.detail, COUNT(*) AS c FROM files f JOIN events e ON e.file_id=f.id WHERE "
                          "(f.source LIKE 'sorted/%' OR f.source LIKE 'intake/%') AND f.status='error' AND "
                          "(e.action LIKE '%error%' OR e.action LIKE '%failed%') GROUP BY e.detail ORDER BY c DESC "
                          "LIMIT 3").fetchall() if "events" in t else []
        out.append(_step(*names[1], processed=done2, ready=n.get("phase2"),
                         in_progress={f"stage {k}": v for k, v in stages.items()},
                         waiting={"Conflicts cards": sum(conflicts.values())} if conflicts else {},
                         ended={"passed to Cleanup": int(fs.get("processed") or 0) + int(fs.get("pending-conflict") or 0),
                                **p2_ex},
                         errors=int(fs.get("error") or 0), error_reasons=[((d or "")[:120], c) for d, c in errs],
                         last_run=r2, time_left=_time_left(n.get("phase2"), r2)))
        # Cleanup (phase 3)
        if "p3_batches" in t:
            done3 = db.execute("SELECT COUNT(*) FROM files f JOIN p3_batches p ON p.name=f.batch WHERE p.status='done'"
                               ).fetchone()[0]
            dry = db.execute("SELECT COUNT(*) FROM p3_batches WHERE status IS NULL OR status != 'done'").fetchone()[0]
            pend = db.execute("SELECT COUNT(*) FROM reviews WHERE status='pending'").fetchone()[0] if "reviews" in t else 0
            alb = db.execute("SELECT COUNT(*) FROM album_splits WHERE status='sent'").fetchone()[0] \
                if "album_splits" in t else 0
            r3 = _last_run(db, ("phase3",))
            out.append(_step(*names[2], processed=done3, ready=n.get("phase3"),
                             in_progress={"batches with a dry run only": dry} if dry else {},
                             waiting={k: v for k, v in (("Review cards", pend), ("album pages in ScanSplitter", alb))
                                      if v},
                             ended={f"excluded/{k}": v for k, v in reasons.items() if k not in P2_REASONS},
                             last_run=r3, time_left=_time_left(n.get("phase3"), r3)))
        else:
            out.append(_step(*names[2], processed=0, ready=n.get("phase3")))
        if "p4_files" in t:
            p4 = db.execute("SELECT dates, location FROM p4_files").fetchall()
            ended: dict[str, int] = {}
            for d, loc in p4:
                for what, raw in (("date", d), ("place", loc)):
                    try:
                        v = json.loads(raw) if raw else None
                    except ValueError:
                        v = raw
                    act = (v.get("action") or v.get("result") or "done") if isinstance(v, dict) else (v or "")
                    if act:
                        key = f"{what}: {str(act)[:40]}"
                        ended[key] = ended.get(key, 0) + 1
            r4 = _last_run(db, ("phase4",))
            out.append(_step(*names[3], processed=len(p4), ready=n.get("phase4"),
                             waiting={"place cards": int(conflicts.get("place") or 0)} if conflicts.get("place") else {},
                             ended=ended, last_run=r4, time_left=_time_left(n.get("phase4"), r4)))
        else:
            out.append(_step(*names[3], processed=0, ready=n.get("phase4")))
        return out
    except sqlite3.Error as exc:
        return out + [_step("Pipeline", "", available=False, note=str(exc))]
    finally:
        db.close()


# -- services ---------------------------------------------------------------------------------------------------
def _spread(values) -> tuple[list[int], float | None]:
    vals = [float(v) for v in values if v is not None]
    counts = [sum(1 for v in vals if lo <= v < hi) for lo, hi, _ in BANDS]
    return counts, (round(sum(vals) / len(vals), 1) if vals else None)


def _svc(name, use, state="", ok=None, errors=None, top="", conf=None, agreed=None, note="") -> dict:
    counts, avg = _spread(conf) if conf is not None else (None, None)
    return {"name": name, "use": use, "state": state, "ok": ok, "errors": errors, "top_error": top,
            "spread": counts, "average": avg, "agreed": agreed, "note": note}


def _health(cfg) -> dict[str, str]:
    from imagepipe import tools as tl

    if cfg.tools is None:
        return {}
    names = ("scansplitter", "ml", "ollama", "photoprism", "immich")

    def one(name):
        t = getattr(cfg.tools, name, None)
        vals = asdict(t) if t is not None else {}
        if not vals.get("url"):
            return name, "not set up"
        try:
            return name, "up" if tl.check(name, vals).get("ok") else "down"
        except Exception:  # noqa: BLE001 - a status page never fails on one tool
            return name, "down"

    with ThreadPoolExecutor(len(names)) as ex:
        return dict(ex.map(one, names))


def _services(cfg, health: dict) -> list[dict]:
    db = _ro(cfg.manifest)
    out = []
    try:
        t = _tables(db) if db is not None else set()
        if db is not None and "files" in t:
            written = db.execute("SELECT COUNT(*) FROM files WHERE sha256_written IS NOT NULL").fetchone()[0] \
                if "sha256_written" in _cols(db, "files") else None
            wf = db.execute("SELECT COUNT(*) FROM conflicts WHERE field='write'").fetchone()[0] if "conflicts" in t else 0
            out.append(_svc("exiftool", "reads and writes metadata (Fingerprinting, Enrich)", "built in", written, wf,
                            "write failures (Conflicts tab)" if wf else "", note="gives no confidence"))
        if db is not None and "album_splits" in t:
            st = dict(db.execute("SELECT status, COUNT(*) FROM album_splits GROUP BY status").fetchall())
            top = db.execute("SELECT note, COUNT(*) AS n FROM album_splits WHERE status='error' GROUP BY note "
                             "ORDER BY n DESC LIMIT 1").fetchone()
            out.append(_svc("ScanSplitter", "cuts album pages and photo PDFs into photos",
                            health.get("scansplitter", ""), int(st.get("split") or 0), int(st.get("error") or 0),
                            (top[0] or "")[:120] if top else "", note="gives no confidence"))
        else:
            out.append(_svc("ScanSplitter", "cuts album pages and photo PDFs into photos", health.get("scansplitter", ""),
                            note="gives no confidence"))
        if db is not None and "p3_files" in t:
            rows = db.execute("SELECT cls_conf, cls_how FROM p3_files WHERE cls IS NOT NULL").fetchall()
            ml = [r[0] for r in rows if "ollama" not in (r[1] or "").lower()]
            oll = [r[0] for r in rows if "ollama" in (r[1] or "").lower()]
            agreed = None
            if "reviews" in t:
                a = dict(db.execute("SELECT status, COUNT(*) FROM reviews WHERE kind='classify' AND dry=0 AND status IN "
                                    "('accepted', 'rejected') GROUP BY status").fetchall())
                tot = sum(a.values())
                agreed = (int(a.get("accepted") or 0), tot) if tot else None
            out.append(_svc("imagepipe-ml classifier", "photo / screenshot / meme / document (Cleanup)",
                            health.get("ml", ""), len(ml), None, "", ml, agreed))
            sims = []
            agreed2 = None
            if "reviews" in t:
                for (d,) in db.execute("SELECT detail FROM reviews WHERE kind IN ('duplicate', 'crop') AND dry=0"):
                    try:
                        v = json.loads(d or "{}").get("similarity")
                        if v is not None:
                            sims.append(float(v))
                    except (ValueError, AttributeError):
                        pass
                a = dict(db.execute("SELECT status, COUNT(*) FROM reviews WHERE kind IN ('duplicate', 'crop') AND dry=0 "
                                    "AND status IN ('accepted', 'rejected') GROUP BY status").fetchall())
                tot = sum(a.values())
                agreed2 = (int(a.get("accepted") or 0), tot) if tot else None
            out.append(_svc("imagepipe-ml look-alikes", "near-copies and crops (Cleanup)", health.get("ml", ""),
                            len(sims), None, "", sims, agreed2, note="confidence = similarity %"))
        place = {"own": [], "geoclip": [], "both": [], "ollama": []}
        agreed_p = {k: [0, 0] for k in place}
        if db is not None and "conflicts" in t:
            for cands, chosen, status in db.execute("SELECT candidates, chosen, status FROM conflicts WHERE field='place'"):
                try:
                    cl = json.loads(cands or "[]")
                    ch = json.loads(chosen) if chosen else None
                except ValueError:
                    continue
                for c in cl:
                    k = c.get("key")
                    if k in place:
                        place[k].append(c.get("confidence"))
                        if status == "resolved" and ch is not None:
                            agreed_p[k][1] += 1
                            agreed_p[k][0] += 1 if ch.get("key") == k else 0
        oll = (oll if db is not None and "p3_files" in t else []) + place["ollama"]
        ag = agreed_p["ollama"]
        out.append(_svc("Ollama", "classifying tie-breaks, photo boxes, place guesses", health.get("ollama", ""),
                        len(oll), None, "", oll, tuple(ag) if ag[1] else None))
        for key, name, use in (("own", "Own-photos place guesser", "place guesses from your look-alike photos (Enrich)"),
                               ("geoclip", "GeoCLIP", "second opinion on places (Enrich)")):
            vals = place[key] + place["both"]
            ag = agreed_p[key]
            out.append(_svc(name, use, "built in" if key == "own" else health.get("ml", ""), len(vals), None, "",
                            vals, tuple(ag) if ag[1] else None))
        for name, key, use in (("PhotoPrism", "photoprism", "library (Phase 6)"), ("Immich", "immich", "library (Phase 6)"),
                               ("Paperless", None, "documents (later)")):
            out.append(_svc(name, use, health.get(key, "") if key else "", note="not used yet"))
        return out
    except sqlite3.Error as exc:
        return out + [_svc("services", "", note=f"not available: {exc}")]
    finally:
        if db is not None:
            db.close()


# -- other file types, space, journey -------------------------------------------------------------------------
def _other_types(cfg) -> list[dict]:
    if cfg.triage is None:
        return []
    db = _ro(cfg.triage.database)
    if db is None:
        return []
    try:
        cats = cfg.triage.categories or {}
        rows = db.execute("SELECT bucket, COUNT(*), COALESCE(SUM(size), 0) FROM files WHERE status='done' "
                          "GROUP BY bucket ORDER BY bucket").fetchall()
        out = []
        for b, n, size in rows:
            name = (b or "").split("/", 1)[-1]
            pipe = (cats.get(name) or {}).get("pipeline") or ("quarantine" if (b or "").startswith("quarantine") else "none")
            out.append({"category": b, "files": n, "bytes": size,
                        "picked_up_by": {"imagepipe": "ImagePipe (photos)", "none": "none yet"}.get(pipe, pipe)})
        return out
    finally:
        db.close()


def _space(cfg) -> list[dict]:
    seen, out = set(), []
    places = []
    if cfg.triage is not None:
        places.append(("filestack (vault)", cfg.triage.filestack))
    places += [("data (manifest, reports)", Path(cfg.manifest).parent), ("config", Path(cfg.path).parent)]
    for label, p in places:
        try:
            u = shutil.disk_usage(p)
        except OSError:
            continue
        if (u.total, u.free) in seen:
            continue
        seen.add((u.total, u.free))
        out.append({"place": label, "path": str(p), "free": u.free, "total": u.total})
    return out


def _snapshot_path(cfg) -> Path:
    return cfg.reports_dir / "status" / "last-report.json"


def _counts(steps: list[dict], services: list[dict]) -> dict:
    snap = {}
    for s in steps:
        for k, v in (s.get("ended") or {}).items():
            snap[f"{s['name']}|{k}"] = v
    for v in services:
        if isinstance(v.get("ok"), int):
            snap[f"service|{v['name']}"] = v["ok"]
    return snap


def build(cfg, health: bool = True) -> dict:
    """Everything the Status tab and the report show (health: also ask each service whether it is up)."""
    steps = _triage(cfg) + _pipeline(cfg)
    steps += [_step("Phase 5", "enhance, AI description and tags, digiKam faces", built=False),
              _step("Phase 6", "snapshot, PhotoPrism + Immich library", built=False)]
    services = _services(cfg, _health(cfg) if health else {})
    last: dict = {}
    sp = _snapshot_path(cfg)
    if sp.is_file():
        try:
            last = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last = {}
    base = last.get("counts") or {}
    for s in steps:
        s["ended_since"] = {k: v - base.get(f"{s['name']}|{k}", 0) for k, v in (s.get("ended") or {}).items()} \
            if last else {}
    for v in services:
        v["ok_since"] = (v["ok"] - base.get(f"service|{v['name']}", 0)) if last and isinstance(v.get("ok"), int) else None
    other = _other_types(cfg)
    journey = []
    tri = next((s for s in steps if s["name"] == "Triage"), None)
    if tri and tri.get("processed") is not None:
        journey.append(("Sorted by triage", tri["processed"], f"{tri['ready'] or 0:,} to go"))
    photos = sum(o["files"] for o in other if "ImagePipe" in o["picked_up_by"])
    if other:
        journey.append(("Photos", photos, "sent to the photo flow"))
    fp = next((s for s in steps if s["name"].endswith("Fingerprinting")), None)
    if fp and fp.get("processed") is not None:
        journey.append(("In ImagePipe", fp["processed"], "fingerprinted so far"))
    excluded = sum(v for s in steps for k, v in (s.get("ended") or {}).items() if k.startswith("excluded/"))
    journey.append(("Set aside", excluded, "kept in excluded/<reason>"))
    journey.append(("In the library", 0, "Phase 6 not built yet"))
    return {"version": __version__, "at": datetime.now(cfg.tz).strftime("%Y-%m-%d %H:%M"),
            "last_report": last.get("at"), "journey": journey, "steps": steps, "services": services,
            "other_types": other, "space": _space(cfg)}


# -- the report ---------------------------------------------------------------------------------------------------
def _n(v) -> str:
    return "-" if v is None else f"{v:,}" if isinstance(v, int) else str(v)


def to_markdown(st: dict) -> str:
    L = [f"# ImagePipe status - {st['at']}", "", f"Version {st['version']}. Last report: {st['last_report'] or 'none'}.",
         "", "## The whole journey", "", "| | Files | |", "|---|---:|---|"]
    L += [f"| {a} | {_n(b)} | {c} |" for a, b, c in st["journey"]]
    L += ["", "## Steps", "", "| Step | Processed | Ready | In progress | Waiting on you | Errors | Last run | Time left |",
          "|---|---:|---:|---|---|---:|---|---|"]
    for s in st["steps"]:
        if not s.get("built"):
            L.append(f"| {s['name']} ({s['sub']}) | not built yet | | | | | | |")
            continue
        lr = s.get("last_run") or {}
        L.append(f"| {s['name']} | {_n(s['processed'])} | {_n(s['ready'])} | "
                 f"{', '.join(f'{k} {v:,}' for k, v in s['in_progress'].items()) or '-'} | "
                 f"{', '.join(f'{k} {v:,}' for k, v in s['waiting'].items()) or '-'} | {_n(s['errors'])} | "
                 f"{(lr.get('finished') or lr.get('started') or '-')[:16]} {_fmt_secs(lr.get('seconds'))} | "
                 f"{_fmt_secs(s.get('time_left')) or '-'} |")
    for s in st["steps"]:
        if s.get("ended") or s.get("error_reasons"):
            L += ["", f"### {s['name']}: where files ended up", "", "| Ended up | Total | Since last report |",
                  "|---|---:|---:|"]
            L += [f"| {k} | {v:,} | {_n((s.get('ended_since') or {}).get(k))} |" for k, v in s["ended"].items()]
            if s.get("error_reasons"):
                L += ["", "Top error reasons: " + "; ".join(f"{w} ({n:,})" for w, n in s["error_reasons"])]
    L += ["", "## Services", "", "| Service | State | Used for | Processed OK | Since last report | Errors | "
          "Confidence (" + " / ".join(b[2] for b in BANDS) + ") | Average | You agreed |",
          "|---|---|---|---:|---:|---:|---|---:|---:|"]
    for v in st["services"]:
        ag = v.get("agreed")
        L.append(f"| {v['name']} | {v['state'] or '-'} | {v['use']} | {_n(v['ok'])} | {_n(v.get('ok_since'))} | "
                 f"{_n(v['errors'])} | {' / '.join(map(str, v['spread'])) if v['spread'] else v['note'] or '-'} | "
                 f"{_n(v['average'])} | {f'{round(100 * ag[0] / ag[1])}% ({ag[0]} of {ag[1]})' if ag else '-'} |")
    if st["other_types"]:
        L += ["", "## File types", "", "| Category | Files | Size | Picked up by |", "|---|---:|---:|---|"]
        L += [f"| {o['category']} | {o['files']:,} | {fmt_bytes(o['bytes'])} | {o['picked_up_by']} |"
              for o in st["other_types"]]
    if st["space"]:
        L += ["", "## Space", "", "| Place | Free | Of |", "|---|---:|---:|"]
        L += [f"| {s['place']} | {fmt_bytes(s['free'])} | {fmt_bytes(s['total'])} |" for s in st["space"]]
    return "\n".join(L) + "\n"


def save(cfg) -> dict:
    st = build(cfg)
    out = cfg.reports_dir / "status"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(cfg.tz).strftime("%Y%m%d-%H%M%S")
    md = out / f"status-{stamp}.md"
    md.write_text(to_markdown(st), encoding="utf-8")
    cv = out / f"status-{stamp}.csv"
    with open(cv, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["section", "name", "what", "total", "since_last_report"])
        for s in st["steps"]:
            for k in ("processed", "ready", "errors"):
                w.writerow(["step", s["name"], k, s.get(k), ""])
            for k, v in (s.get("ended") or {}).items():
                w.writerow(["ended", s["name"], k, v, (s.get("ended_since") or {}).get(k, "")])
        for v in st["services"]:
            w.writerow(["service", v["name"], "processed ok", v["ok"], v.get("ok_since") or ""])
            w.writerow(["service", v["name"], "errors", v["errors"], ""])
            w.writerow(["service", v["name"], "average confidence", v["average"], ""])
    _snapshot_path(cfg).write_text(json.dumps({"at": st["at"], "counts": _counts(st["steps"], st["services"])}),
                                   encoding="utf-8")
    return {"markdown": str(md), "csv": str(cv), "status": st}
