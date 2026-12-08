"""Step 5's Review cards (0.14.0, #11), on the Review tab like every other card - chosen there, done by Process.

- enhance ("Enhancement" - the viewer): the original and the enhanced picture side by side with both scores.
  Keep enhanced / Keep original (the enhanced copy is deleted) / Keep both / Corrupt / Move to.
- quality ("Blurry / accidental"): Keep (carries on with its quality/... keyword) / Corrupt / Move to.
"""

from __future__ import annotations

CHOICES = {"enhance": ("enhanced", "original", "both", "corrupt"), "quality": ("keep", "corrupt")}
DONE = {"enhanced": "accepted", "original": "rejected", "both": "accepted", "keep": "rejected", "corrupt": "corrupt"}


def apply_card(p, rv, action: str) -> str:
    from imagepipe.moving import move_photo
    from imagepipe.phase3.run import Stale
    from imagepipe.step5 import ops

    ops.schema(p.m.db)
    f = p.row(rv["file_id"])
    if f is None or f["status"] in ("excluded", "moved-out"):
        raise Stale("the photo was already moved")

    def close(status: str, note: str) -> None:
        p.m.db.execute("UPDATE reviews SET status=?, decided_at=?, note=? WHERE id=?",
                       (status, p.m.now(), note[:300], rv["id"]))

    if action.startswith("move:") or action == "corrupt":
        if rv["kind"] == "enhance":  # the enhanced copy is Cur8's own temporary file: it goes
            ops.keep_choice(p, f, "original")
        msg = move_photo(p, f, action[5:], "moved on the Review tab") if action.startswith("move:") else \
            (p.exclude(f, "10-corrupt", "marked corrupt on the Review tab") or "moved to 10-corrupt")
        close("accepted" if action.startswith("move:") else "corrupt", msg)
        return msg
    if rv["kind"] == "enhance":
        msg = ops.keep_choice(p, f, action)
    else:  # quality: keep - it carries on, the keyword is written with the final write
        msg = "kept - carries on with its quality keyword"
    close(DONE[action], msg)
    return msg
