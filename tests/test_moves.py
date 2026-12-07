"""0.14.0 #10: Move to on every review card, per photo on cards with several photos, and Move all."""

from __future__ import annotations

from pathlib import Path

import pytest

from imagepipe.manifest import Manifest
from imagepipe.phase2.run import run_phase2
from imagepipe.phase3.run import list_reviews
from tests.test_phase3 import _add_review, decisions_listing, needs_exiftool, picture, save, setup


def _files(cfg):
    m = Manifest(cfg.manifest, cfg.tz)
    try:
        return {r[0]: (r[1], r[2] or "", r[3]) for r in
                m.db.execute("SELECT id, status, excluded_reason, pipeline_id FROM files")}
    finally:
        m.close()


@needs_exiftool
def test_each_picture_moved_on_its_own_and_move_all(tmp_path, monkeypatch):
    from imagepipe.phase3 import decisions

    cfg, stack, fake = setup(tmp_path, monkeypatch)
    try:
        img = stack / "sorted" / "images" / "g"
        for n in range(8):
            save(picture(200 + n), img / f"p{n}.jpg", date=f"2015:06:14 1{n}:00:00")
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        f = [r[0] for r in m.db.execute("SELECT id FROM files WHERE status='processed' ORDER BY rel_path")]
        pair = _add_review(m, "duplicate", f[0], f[1])                                        # both documents
        g1 = [_add_review(m, "duplicate", f[2], f[3]), _add_review(m, "crop", f[3], f[4])]    # keep 4, 2 to docs
        g2 = [_add_review(m, "duplicate", f[5], f[6]), _add_review(m, "duplicate", f[6], f[7])]  # Move all
        m.close()
        with pytest.raises(ValueError, match="Move to list"):
            decisions.save(cfg, "reviews", [{"id": pair, "moves": {str(f[0]): "excluded/02-pixel-dup"}}])
        with pytest.raises(ValueError, match="isn't on this card"):
            decisions.save(cfg, "reviews", [{"id": pair, "moves": {str(f[5]): "sorted/documents"}}])
        with pytest.raises(ValueError, match="kept and moved"):
            decisions.save(cfg, "reviews", [{"group": g1, "keep": [f[2]], "moves": {str(f[2]): "sorted/documents"}}])
        with pytest.raises(ValueError, match="Move all"):
            decisions.save(cfg, "reviews", [{"group": g2, "keep": [], "moves": {str(f[5]): "sorted/documents"}}])
        decisions.save(cfg, "reviews", [
            {"id": pair, "choice": "", "moves": {str(f[0]): "sorted/documents", str(f[1]): "sorted/documents"}},
            {"group": g1, "keep": [f[4]], "moves": {str(f[2]): "sorted/documents"}},
            {"group": g2, "keep": [], "moves": {str(x): "excluded/18-junk" for x in f[5:8]}}])
        items = {i["id"]: i for i in list_reviews(cfg, "pending")["items"]}
        assert items[pair]["choice"] == "moves" and items[pair]["moves"] == {str(f[0]): "sorted/documents",
                                                                           str(f[1]): "sorted/documents"}
        assert items[g2[0]]["moves"][str(f[6])] == "excluded/18-junk"
        st = decisions.status(cfg, "reviews")
        assert st["undecided"] == 0 and st["clashes"] == []
        res = decisions.process(cfg, "reviews")
        assert res["failed"] == 0
        files = _files(cfg)
        for i in (0, 1, 2):                         # documents: not duplicates, nothing merged from them
            assert files[f[i]][0] == "excluded" and files[f[i]][1].startswith("05-document")
        assert files[f[3]][1].startswith("08-size-dup")                 # merged into the kept one as usual
        assert files[f[4]][0] in ("processed", "pending-conflict")
        for i in (5, 6, 7):
            assert files[f[i]][1].startswith("18-junk")
        assert len(list((stack / "sorted" / "documents").glob("*.jpg"))) == 3
        m = Manifest(cfg.manifest, cfg.tz)
        merged_from = {r[0] for r in m.db.execute("SELECT loser_id FROM merges")}
        status = {r[0]: r[1] for r in m.db.execute("SELECT id, status FROM reviews")}
        m.close()
        assert not merged_from & {f[0], f[1], f[2], f[5], f[6], f[7]} and f[3] in merged_from
        assert status[pair] == "moved" and status[g2[0]] == status[g2[1]] == "moved"
    finally:
        fake.close()


@needs_exiftool
def test_move_to_on_one_picture_cards(tmp_path, monkeypatch):
    from imagepipe.phase3 import decisions

    cfg, stack, fake = setup(tmp_path, monkeypatch)
    try:
        img = stack / "sorted" / "images" / "s"
        for n in range(3):
            save(picture(230 + n), img / f"p{n}.jpg", date=f"2015:06:14 1{n}:00:00")
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        f = [r[0] for r in m.db.execute("SELECT id FROM files WHERE status='processed' ORDER BY rel_path")]
        small = _add_review(m, "small", f[0], proposal="09-small-no-match", detail={"long_edge": 300})
        album = _add_review(m, "album", f[1], proposal="album-page", detail={"regions": 3})
        m.close()
        decisions.save(cfg, "reviews", [{"id": small, "choice": "move:excluded/18-junk"},
                                        {"id": album, "choice": "move:sorted/documents"}])
        assert decisions.process(cfg, "reviews")["done"] == 2
        files = _files(cfg)
        assert files[f[0]][1].startswith("18-junk") and files[f[1]][1].startswith("05-document")
    finally:
        fake.close()


@needs_exiftool
def test_conflict_card_photos_moved(tmp_path, monkeypatch):
    """A merged copy moved on its own comes back first (nothing of it stays merged), then goes to its place; moving
    the card's own photo closes the card."""
    from imagepipe.phase2 import meta
    from imagepipe.phase3 import decisions
    from imagepipe.phase3.run import review_actor

    cfg, stack, fake = setup(tmp_path, monkeypatch)
    try:
        img = stack / "sorted" / "images" / "d"
        save(picture(240), img / "c.jpg", date="2008:08:30 20:00:00")
        save(picture(241), img / "d.jpg", date="2008:08:30 20:30:00")
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        ids = {Path(r[1]).name: r[0] for r in m.db.execute("SELECT id, original_path FROM copies WHERE role='original'")}
        m.close()
        p = review_actor(cfg)
        keep, lo = p.row(ids["d.jpg"]), p.row(ids["c.jpg"])
        p.apply_duplicate(keep, meta.read_meta(p.tools.r, keep["current_path"]), lo,
                          meta.read_meta(p.tools.r, lo["current_path"]), 95.0)
        p.m.db.commit()
        p.close()
        conf = next(r for r in decisions_listing(cfg) if r["field"] == "date")
        c_val = next(x for x in conf["candidates"] if x.get("file_id") == ids["c.jpg"])
        with pytest.raises(ValueError, match="being moved"):
            decisions.save(cfg, "conflicts", [{"id": conf["id"], "choice": c_val["key"],
                                               "moves": {str(ids["c.jpg"]): "sorted/documents"}}])
        decisions.save(cfg, "conflicts", [{"id": conf["id"], "choice": "",
                                           "moves": {str(ids["c.jpg"]): "sorted/documents",
                                                     str(ids["d.jpg"]): "sorted/documents"}}])
        assert decisions.status(cfg, "conflicts")["undecided"] == 0          # moves alone are a decision
        assert decisions.process(cfg, "conflicts")["failed"] == 0
        files = _files(cfg)
        assert files[ids["c.jpg"]][1].startswith("05-document") and files[ids["d.jpg"]][1].startswith("05-document")
        assert not decisions_listing(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        assert not m.db.execute("SELECT COUNT(*) FROM merges").fetchone()[0]          # the merge was taken off
        m.close()
    finally:
        fake.close()
