"""Phase 2 dry run (#145): what a real run would do to a batch, without changing anything.

For each waiting photo in the chosen batches it reads the file where it is now (nothing is moved),
works out its ID, SHA-256 and pixel fingerprint, and checks it against the photos already kept and
the rest of its batch - the same rules as stages 2 and 4. Nothing is written to the manifest or into
any photo; the batches stay waiting. One CSV row per photo, plus a summary, under reports/phase2/.

Batches are each checked against what is already processed; copies between two batches that have not
run yet are only found when the earlier one really runs.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from imagepipe import ids
from imagepipe.phase2 import meta
from imagepipe.phase2.run import Phase2, Phase2Error, say
from imagepipe.progress import Progress

COLUMNS = ("batch", "pipeline_id", "path", "result", "detail")


def _batches(p: Phase2, batch: str | None, count: int | None) -> list[str]:
    if batch:
        r = p.m.db.execute("SELECT status FROM batches WHERE name=?", (batch,)).fetchone()
        if r is None:
            raise Phase2Error(f"No batch named '{batch}'")
        return [batch]
    rows = p.m.db.execute("SELECT name FROM batches WHERE status IN ('planned', 'processing') ORDER BY "
                          "status != 'processing', name NOT LIKE 'pp-%', month IS NULL, name").fetchall()
    names = [r[0] for r in rows]
    return names if count is None else names[:count]


def _earlier_pixel(p: Phase2, px: str, batch: str):
    return p.m.db.execute(
        "SELECT pipeline_id FROM files WHERE pixel_hash=? AND pipeline_id IS NOT NULL AND (batch IS NULL OR batch != ?) "
        "AND status NOT IN ('excluded', 'missing', 'waiting', 'error', 'held') ORDER BY id LIMIT 1",
        (px, batch)).fetchone()


def dry_run(cfg, batch: str | None = None, count: int | None = 1) -> dict:
    if cfg.phase2 is None or not cfg.phase2.enabled:
        raise Phase2Error("Phase 2 is switched off (Settings > Phase 2).")
    p = Phase2(cfg)
    stats: Counter = Counter()
    try:
        names = _batches(p, batch, count)
        rows = []
        for b in names:
            rows += p.m.db.execute("SELECT * FROM files WHERE batch=? AND status='waiting' ORDER BY id", (b,)).fetchall()
        say("Dry run - nothing moves, nothing is written. " +
            (f"Batches: {len(names):,} ({names[0]} to {names[-1]}); photos waiting: {len(rows):,}" if names
             else "No batch waiting."))
        out = cfg.reports_dir / "phase2"
        out.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(cfg.tz).strftime("%Y%m%d-%H%M%S")
        csv_path = out / f"phase2-dry-run-{stamp}.csv"
        results: list[dict] = []
        found: dict[int, dict] = {}
        with Progress("Fingerprinting dry run", total=len(rows), total_bytes=sum(r["size"] or 0 for r in rows)) as prog:
            for r in rows:
                path = Path(r["current_path"])
                prog.set_extra(path.name)
                rec = {"batch": r["batch"], "pipeline_id": "", "path": str(path), "result": "", "detail": ""}
                if not path.is_file():
                    rec.update(result="missing", detail="not on disk any more")
                    results.append(rec)
                    prog.update()
                    continue
                try:
                    md = meta.read_meta(p.tools.r, path)
                    sha = meta.sha256_file(path)
                    phash, err = meta.pixel_hash(path)
                except OSError as exc:
                    rec.update(result="error", detail=str(exc))
                    results.append(rec)
                    prog.update(1, r["size"] or 0)
                    continue
                if err:
                    rec.update(result="would exclude: 10-corrupt", detail=f"doesn't decode: {err}")
                    results.append(rec)
                    prog.update(1, r["size"] or 0)
                    continue
                pid = ids.id_from_name(path.name)
                if not pid and ids.is_id(md.get("identifier")):
                    pid = md["identifier"]
                if pid:
                    other = p.m.db.execute("SELECT sha256, sha256_written FROM files WHERE pipeline_id=? AND id != ?",
                                           (pid, r["id"])).fetchone()
                    if other is not None:
                        same = sha in (other["sha256"], other["sha256_written"])
                        rec.update(pipeline_id=pid,
                                   result="would exclude: 01-exact-dup" if same else "would hold",
                                   detail=f"carries the ID of {pid}" + (" (same file)" if same else
                                                                         " but the file has changed"))
                        results.append(rec)
                        prog.update(1, r["size"] or 0)
                        continue
                rec["pipeline_id"] = pid or "(new ID)"
                fixed = meta.true_extension(path)
                if fixed:
                    rec["detail"] = f"extension corrected to .{fixed}"
                found[r["id"]] = {"rec": rec, "sha": sha, "px": phash, "batch": r["batch"], "row": r, "md": md}
                results.append(rec)
                prog.update(1, r["size"] or 0)
        # stage 4: byte-identical, then pixel-identical, within each batch and against photos already kept
        by_sha: dict = defaultdict(list)
        for fid, f in found.items():
            by_sha[(f["batch"], f["sha"])].append(fid)
        losers: set[int] = set()
        for (b, sha), group in by_sha.items():
            earlier = p.earlier_copy(sha, b)
            if earlier is None and len(group) == 1:
                continue
            if earlier is not None:
                keeper, lose = earlier["pipeline_id"], group
            else:
                group = sorted(group, key=lambda i: p.score(found[i]["row"], found[i]["md"]), reverse=True)
                keeper, lose = found[group[0]]["rec"]["pipeline_id"] + f" ({Path(found[group[0]]['rec']['path']).name})", \
                    group[1:]
            for i in lose:
                found[i]["rec"].update(result="would exclude: 01-exact-dup", detail=f"byte-identical to {keeper}")
                losers.add(i)
        by_px: dict = defaultdict(list)
        for fid, f in found.items():
            if fid not in losers and f["px"]:
                by_px[(f["batch"], f["px"])].append(fid)
        for (b, px), group in by_px.items():
            earlier = _earlier_pixel(p, px, b)
            if earlier is None and len(group) == 1:
                continue
            if earlier is not None:
                keeper, lose = earlier[0], group
            else:
                group = sorted(group, key=lambda i: p.score(found[i]["row"], found[i]["md"]), reverse=True)
                keeper, lose = found[group[0]]["rec"]["pipeline_id"] + f" ({Path(found[group[0]]['rec']['path']).name})", \
                    group[1:]
            for i in lose:
                found[i]["rec"].update(result="would exclude: 02-pixel-dup",
                                       detail=f"same pixels as {keeper}; its details would be merged into that photo "
                                              "(disagreeing dates or places go to the Conflicts tab)")
                losers.add(i)
        for fid, f in found.items():
            if fid not in losers:
                ext = f["rec"]["detail"].rsplit(".", 1)[-1] if f["rec"]["detail"].startswith("extension") else \
                    Path(f["rec"]["path"]).suffix.lstrip(".")
                f["rec"]["result"] = "would keep"
                f["rec"]["detail"] = "; ".join(x for x in (f["rec"]["detail"], f"ID written, renamed <ID>.{ext}") if x)
        for rec in results:
            stats[rec["result"]] += 1
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(results)
        say("Result: " + (", ".join(f"{v:,} {k}" for k, v in sorted(stats.items())) or "nothing to do"))
        say(f"Report: {csv_path}")
        return {"status": "finished", "batches": names, "stats": dict(stats), "report": str(csv_path)}
    finally:
        p.close()
