"""Camera photos that were set aside as screenshots (0.13.0, item I).

Before 0.13.0 the image model alone could move a picture to excluded/06-screenshot automatically, camera details
or not, so some real photos went there. "Review set-aside camera photos" (Tools tab, `cur8 phase3 setaside-cards`)
makes a Review card for each picture in 06-screenshot that has a camera make or model (a scanner doesn't count).
Nothing moves until you choose: "Bring it back" returns it to the flow as a photo; "Leave it set aside" keeps it
where it is. Re-running makes no second card for a picture.
"""

from __future__ import annotations

import json
from pathlib import Path

from imagepipe.fspath import to_db
from imagepipe.manifest import Manifest
from imagepipe.phase2 import meta
from imagepipe.phase3 import features as ft
from imagepipe.phase3.recheck import review_rules
from imagepipe.triage.apply import free_name, transfer

KIND = "setaside"


def say(msg: str) -> None:
    print(msg, flush=True)


def candidates(db) -> list:
    rows = db.execute(
        "SELECT * FROM files WHERE status='excluded' AND excluded_reason LIKE '06-screenshot%' AND "
        "(COALESCE(camera_make, '') != '' OR COALESCE(camera_model, '') != '') AND id NOT IN "
        "(SELECT file_id FROM reviews WHERE kind=?) ORDER BY id", (KIND,)).fetchall()
    return [r for r in rows if not ft.is_scanner(r["camera_make"], r["camera_model"])]


def make_cards(cfg) -> dict:
    from imagepipe.phase3.run import p3_schema

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        p3_schema(m.db)
        rows = candidates(m.db)
        now = m.now()
        for r in rows:
            cam = " ".join(x for x in (r["camera_make"], r["camera_model"]) if x)
            m.db.execute("INSERT INTO reviews (kind, file_id, other_id, proposal, detail, auto, dry, status, batch, "
                         "created_at, rules) VALUES (?, ?, NULL, ?, ?, 0, 0, 'pending', ?, ?, ?)",
                         (KIND, r["id"], "back to the photos", json.dumps({"camera": cam,
                                                                             "set_aside": r["excluded_reason"]}),
                          r["batch"], now, review_rules(KIND)))
        m.db.commit()
        say(f"{len(rows):,} camera photo(s) in excluded/06-screenshot now have a Review card "
            "(Review > Review cards > Set-aside camera photos). Nothing was moved.")
        return {"status": "finished", "cards": len(rows)}
    finally:
        m.close()


def bring_back(p, f) -> str:
    """The picture returns from excluded/06-screenshot into the flow as a photo (processing/<batch>/...)."""
    src = Path(f["current_path"])
    dest_dir = p.processing / (f["batch"] or "returned") / (f["category"] or "images") / \
        Path(f["rel_path"] or "x").parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = free_name(dest_dir / f"{f['pipeline_id']}{src.suffix}")
    transfer(str(src), dest, None, p.tc.verify)
    side = meta.sidecar_for(src)
    if side.is_file():
        transfer(str(side), meta.sidecar_for(dest), None, p.tc.verify)
    p.update(f["id"], status="processed", excluded_reason=None, keeper_pipeline_id=None, current_path=to_db(str(dest)))
    p.m.db.execute("UPDATE p3_files SET cls='photo', cls_how=COALESCE(cls_how, '') || '; brought back on the Review "
                   "tab' WHERE file_id=?", (f["id"],))
    # Step 4 hasn't seen it: its batch is done again by the next Step 4 run (only the photos it hasn't done)
    p.m.db.execute("UPDATE p4_batches SET status=NULL WHERE name=? AND status='done'", (f["batch"],)) \
        if p.m.db.execute("SELECT 1 FROM sqlite_master WHERE name='p4_batches'").fetchone() else None
    p._drop_excluded_csv(f["pipeline_id"], str(src))
    p.m.event(p.run_id, f["id"], "phase3", "returned", "camera photo brought back from 06-screenshot")
    return f"brought back to {dest_dir}"
