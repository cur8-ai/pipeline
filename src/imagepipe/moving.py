"""Moving one photo in the flow to any endpoint (0.14.0): Move to on every card (#10), the Move files tool (#13)
and the People tab.

A photo moved this way is not a duplicate: nothing is merged from it into another photo and it keeps its own
metadata. Excluded and quarantine endpoints work as they always have (the photo is set aside, its manifest row says
where). A sorted category that feeds the image pipeline (images, raw ...) puts the photo back in line for Step 2:
its manifest row gives up the pipeline ID (the file keeps it in its name, so Step 2 finds the same ID again) and is
marked `moved-out`. Never deletes anything.
"""

from __future__ import annotations

import json

from imagepipe import endpoints


COMPANION_EXT = {".mov", ".mp4", ".m4v", ".json", ".aae"}


class MoveRefused(ValueError):
    pass


def move_keys(cfg) -> set[str]:
    return {e.key for e in endpoints.move_list(cfg)} if cfg.triage is not None else set()


def valid(cfg, key: str) -> bool:
    return bool(key) and key in move_keys(cfg)


def parse_moves(cfg, raw, allowed_ids) -> dict[int, str]:
    """{file id: endpoint} from a saved card (keys may be strings). Every photo must be on the card and every place
    in the Move to list (Settings > Endpoints)."""
    if not raw:
        return {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    out: dict[int, str] = {}
    ok = move_keys(cfg)
    for k, v in dict(raw).items():
        fid, key = int(k), str(v or "")
        if not key:
            continue
        if fid not in set(allowed_ids):
            raise MoveRefused(f"photo {fid} isn't on this card")
        if key not in ok:
            raise MoveRefused(f"'{key}' isn't in the Move to list (Settings > Endpoints)")
        out[fid] = key
    return out


def dump(moves: dict[int, str]) -> str | None:
    return json.dumps({str(k): v for k, v in sorted(moves.items())}) if moves else None


def load(raw) -> dict[int, str]:
    if not raw:
        return {}
    return {int(k): v for k, v in (json.loads(raw) if isinstance(raw, str) else raw).items() if v}


def is_pipeline_category(cfg, key: str) -> bool:
    if not key.startswith("sorted/") or cfg.triage is None:
        return False
    return key.split("/", 1)[1] in set(cfg.triage.categories_for("imagepipe"))


def move_photo(p, f, key: str, why: str) -> str:
    """Move manifest photo `f` (a row) to endpoint `key` with actor `p` (a Phase2). Returns what was done."""
    own = f"sorted/{f['category'] or 'images'}"
    if key == own and f["status"] != "excluded":
        return "kept where it is (its own category)"
    from pathlib import Path

    d, reason = endpoints.path_of(p.cfg, key)
    p.m.db.execute("DELETE FROM flags WHERE file_id=? AND flag='album-page'", (f["id"],))
    src = Path(f["current_path"])
    companions = [x for x in src.parent.glob(f"{src.stem}.*") if x != src and x.suffix.lower() in COMPANION_EXT] \
        if src.parent.is_dir() else []
    p.exclude(f, reason, why, dest_dir=d)
    new = Path(p.row(f["id"])["current_path"])
    for c in companions:  # a Live Photo clip / Takeout JSON travels with its photo
        from imagepipe.triage.apply import free_name, transfer

        transfer(str(c), free_name(new.with_suffix(c.suffix)), None, p.tc.verify)
    if is_pipeline_category(p.cfg, key):  # back in line for Step 2: the new find takes the same ID again
        p.m.db.execute("UPDATE files SET status='moved-out', pipeline_id=NULL, excluded_reason=? WHERE id=?",
                       (f"moved-out to {key} ({f['pipeline_id']}): {why}"[:500], f["id"]))
        return f"moved to {key} - back in line for Step 2"
    return f"moved to {key}"


def close_waiting(p, file_id: int, why: str) -> int:
    """Every waiting Review / Conflicts card naming this photo closes with a note (the photo left the flow)."""
    db, now, n = p.m.db, p.m.now(), 0
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "reviews" in tables:
        n += db.execute("UPDATE reviews SET status='closed', decided_at=?, note=? WHERE status='pending' AND "
                        "(file_id=? OR other_id=?)", (now, why[:300], file_id, file_id)).rowcount
    if "conflicts" in tables:
        n += db.execute("UPDATE conflicts SET status='resolved', chosen=?, resolved_at=?, note=? WHERE "
                        "status='pending' AND file_id=?", (json.dumps({"key": "moved"}), now, why[:300],
                                                           file_id)).rowcount
    if "p5_faces" in tables:
        db.execute("UPDATE p5_faces SET state='photo-moved' WHERE file_id=? AND state='pending'", (file_id,))
    return n
