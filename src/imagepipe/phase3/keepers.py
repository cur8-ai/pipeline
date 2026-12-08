"""Re-check recommendations (0.15.1): the duplicate keeper (#25) run again on every waiting duplicate, crop and group
card, so cards made before 0.14.1 / 0.15.0 recommend the copy today's rule would keep.

Today's rule, as in Step 3: a crop that shows more of the scene wins; a photo on a page scan beats the page; otherwise
the biggest viewable picture (plain borders trimmed, DPI ignored), unless a smaller copy's quality (cur8-enhance) is
`dup_quality_margin` points better and it is at least as sharp. Only the recommendation changes - what Use recommended
gives the card - never a choice you have made. A pair Ollama said were different photos keeps "keep both"; a group
Ollama split into several different photos is left as it is (it can't say which copies go together). Runs in the GPU
turn (cur8-enhance), with live progress and a report on the Logs tab.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime

from imagepipe.progress import Progress


def say(msg: str) -> None:
    print(msg, flush=True)


def choose(p, a, b, d: dict) -> tuple[int, str]:
    """The copy to keep of two photos, with a card's detail d (crop facts) - Step 3's rule."""
    from imagepipe.phase3.run import PAGE_HOLDS_PHOTO, paper_page

    (keep, _k), (lose, _l), why = p.keeper_why(a, b)
    if d.get("shows_more") in (a["id"], b["id"]):
        keep = a if d["shows_more"] == a["id"] else b
        why = "shows more of the scene"
    scene = d.get("scene")
    small, big = sorted((a, b), key=lambda x: (x["width"] or 0) * (x["height"] or 0))
    if d.get("kind") == "crop" and scene is not None and scene < PAGE_HOLDS_PHOTO and paper_page(big):
        keep, why = small, "the photo itself, not a page scan holding it"
    return keep["id"], why


def run_keeper_recheck(cfg, rtype: str = "") -> dict:
    from imagepipe.phase3.run import group_photos, keeper_actor, p3_schema, review_items
    from imagepipe.step5.gpu import gpu_turn

    if rtype not in ("", "duplicate", "crop", "group"):
        raise ValueError("type must be duplicate, crop or group")
    with gpu_turn(cfg, "Re-check recommendations"):
        p = keeper_actor(cfg)
        if p.enh is None:
            p.close()
            raise ValueError("Re-check recommendations needs cur8-enhance (Settings > External tools > cur8-enhance)")
        p3_schema(p.m.db)
        p.run_id = p.m.start_run("keeper-recheck", None)
        out: list = []
        try:
            items = [it for it in review_items(p.m.db, "pending")
                     if (it["type"] == "group" or it["rows"][0]["kind"] in ("duplicate", "crop")) and
                     (not rtype or (rtype == "group") == (it["type"] == "group") and
                      (rtype == "group" or it["rows"][0]["kind"] == rtype))]
            say(f"Re-check recommendations: {len(items):,} waiting card(s)"
                f"{' (' + rtype + ')' if rtype else ' (duplicates, crops, groups)'}")
            with Progress("Re-check recommendations", total=len(items), unit="cards") as prog:
                for it in items:
                    rows = it["rows"]
                    prog.update(extra=f"card {rows[0]['id']}")
                    try:
                        out.append(_one(p, it, rows, group_photos))
                    except Exception as exc:  # noqa: BLE001 - one card never stops the run
                        p.m.db.rollback()
                        out.append([rows[0]["id"], "group" if it["type"] == "group" else rows[0]["kind"],
                                    rows[0]["batch"], "", "error", str(exc)[:300]])
                    p.m.db.commit()
            p.m.finish_run(p.run_id, "finished", {"cards": len(out)})
        finally:
            if p.enh_used and p.enh is not None:
                p.enh.unload()
            p.close()
    rep = cfg.reports_dir / "recheck"
    rep.mkdir(parents=True, exist_ok=True)
    path = rep / f"recheck-recommendations-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["card", "type", "batch", "keep", "result", "why"])
        w.writerows(out)
    counts: dict[str, int] = {}
    for r in out:
        counts[r[4]] = counts.get(r[4], 0) + 1
    say(", ".join(f"{k}: {v:,}" for k, v in sorted(counts.items())) or "nothing to re-check")
    say(f"Report: {path}")
    return {"status": "finished", "checked": len(out), "results": counts, "report": str(path)}


def _one(p, it: dict, rows, group_photos) -> list:
    now = p.m.now()
    if it["type"] == "group":
        d0 = json.loads(rows[0]["detail"] or "{}")
        if len(d0.get("recommend_keep") or []) > 1:
            return [rows[0]["id"], "group", rows[0]["batch"], "", "left",
                    "Ollama said these are several different photos"]
        photos = group_photos(rows)
        pair_detail = {}
        for c in rows:
            pair_detail[frozenset((c["file_id"], c["other_id"]))] = json.loads(c["detail"] or "{}") | {"kind": c["kind"]}
        win, why = p.row(photos[0]), ""
        for fid in photos[1:]:
            other = p.row(fid)
            if win is None or other is None:
                win = win or other
                continue
            k, w = choose(p, win, other, pair_detail.get(frozenset((win["id"], fid)), {}))
            if k != win["id"]:
                win, why = other, w
            elif not why:
                why = w
        n = photos.index(win["id"]) + 1
        before = d0.get("recommend_keep")
        for c in rows:
            d = json.loads(c["detail"] or "{}")
            d["recommend_keep"] = [win["id"]]
            d["keeper_check"] = {"at": now, "keep": n, "why": why}
            p.m.db.execute("UPDATE reviews SET detail=? WHERE id=?", (json.dumps(d), c["id"]))
        changed = before != [win["id"]]
        return [rows[0]["id"], "group", rows[0]["batch"], f"image {n}", "changed" if changed else "stays", why]
    rv = rows[0]
    d = json.loads(rv["detail"] or "{}")
    oc = d.get("ollama_check") or {}
    if d.get("recommend") == "reject" and "different" in str(oc.get("answer", "")):
        return [rv["id"], rv["kind"], rv["batch"], "both", "left", "Ollama said these are different photos"]
    a, b = p.row(rv["file_id"]), p.row(rv["other_id"])
    if a is None or b is None:
        return [rv["id"], rv["kind"], rv["batch"], "", "left", "a photo isn't in the manifest"]
    keep, why = choose(p, a, b, d | {"kind": rv["kind"]})
    rec = "swap" if keep == a["id"] else "accept"
    before = d.get("recommend") or "accept"
    d["recommend"] = rec
    d["why_keep"] = why
    d["keep"] = (a if keep == a["id"] else b)["pipeline_id"]
    d["keeper_check"] = {"at": now, "keep": 1 if rec == "swap" else 2, "why": why}
    p.m.db.execute("UPDATE reviews SET detail=? WHERE id=?", (json.dumps(d), rv["id"]))
    return [rv["id"], rv["kind"], rv["batch"], f"image {1 if rec == 'swap' else 2}",
            "changed" if rec != before else "stays", why]
