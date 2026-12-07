"""0.14.0 Tools > Files by name: Send to ScanSplitter (#12) and Move files (#13)."""

from __future__ import annotations

import pytest

from imagepipe import byname
from imagepipe.manifest import Manifest
from imagepipe.phase2.run import run_phase2
from tests.test_dedupe import env  # noqa: F401 - the same fixture
from tests.test_phase3 import _add_review, album_page, fake_scansplitter, needs_exiftool, picture, save, setup  # noqa: F401


def _row(cfg, fid):
    m = Manifest(cfg.manifest, cfg.tz)
    try:
        return dict(m.db.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone())
    finally:
        m.close()


@needs_exiftool
def test_find_and_move_flow_files(tmp_path, monkeypatch):
    cfg, stack, fake = setup(tmp_path, monkeypatch)
    try:
        img = stack / "sorted" / "images" / "trip"
        save(picture(300), img / "beach.jpg", date="2015:06:14 10:00:00")
        save(picture(301), img / "boat.jpg", date="2015:06:14 11:00:00")
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        rows = {r["rel_path"].rsplit("/", 1)[-1]: dict(r) for r in m.db.execute("SELECT * FROM files")}
        card = _add_review(m, "classify", rows["beach.jpg"]["id"], proposal="06-screenshot")
        m.close()
        beach, boat = rows["beach.jpg"], rows["boat.jpg"]
        res = byname.find(cfg, f"beach.jpg\n{boat['pipeline_id']}\nnothing.jpg\n")
        assert res["missing"] == ["nothing.jpg"]
        by = {e["id"]: e for e in res["found"]}
        assert set(by) == {beach["id"], boat["id"]} and by[beach["id"]]["in_flow"]
        assert "1 Review card" in by[beach["id"]]["waits"]
        with pytest.raises(ValueError, match="Move to list"):
            byname.move(cfg, [{"kind": "flow", "id": beach["id"], "dest": "excluded/02-pixel-dup"}])
        out = byname.move(cfg, [{"kind": "flow", "id": beach["id"], "dest": "excluded/18-junk"},
                                {"kind": "flow", "id": boat["id"], "dest": "sorted/documents"}])
        assert out["moved"] == 2 and not out["failed"]
        m = Manifest(cfg.manifest, cfg.tz)
        st, note = m.db.execute("SELECT status, note FROM reviews WHERE id=?", (card,)).fetchone()
        m.close()
        assert st == "closed" and "Move files tool" in note
        assert _row(cfg, beach["id"])["excluded_reason"].startswith("18-junk")
        # back to sorted/images: in line for Step 2 again, with the same ID
        pid = boat["pipeline_id"]
        out = byname.move(cfg, [{"kind": "flow", "id": boat["id"], "dest": "sorted/images"}])
        assert out["moved"] == 1
        old = _row(cfg, boat["id"])
        assert old["status"] == "moved-out" and old["pipeline_id"] is None
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        again = m.db.execute("SELECT status FROM files WHERE pipeline_id=?", (pid,)).fetchone()
        m.close()
        assert again is not None and again[0] in ("processed", "pending-conflict")
    finally:
        fake.close()


@needs_exiftool
def test_send_to_scansplitter_by_name(tmp_path, monkeypatch, fake_scansplitter):  # noqa: F811
    from imagepipe.tools import ScanSplitterTool

    url, ss = fake_scansplitter
    cfg, stack, fake = setup(tmp_path, monkeypatch)
    cfg.tools.scansplitter = ScanSplitterTool(url=url)
    try:
        img = stack / "sorted" / "images" / "albums"
        save(album_page(9), img / "page.jpg", model="Perfection V600")
        run_phase2(cfg)
        m = Manifest(cfg.manifest, cfg.tz)
        fid, pid = m.db.execute("SELECT id, pipeline_id FROM files").fetchone()
        m.close()
        res = byname.send_to_scansplitter(cfg, [f"{pid}.jpg", "missing.jpg"])
        assert res["sent"] == 1 and res["missing"] == ["missing.jpg"]
        assert any(p.get("name", "").startswith("Cur8 manual") for p in ss.projects.values())
        st = _row(cfg, fid)["status"]
        assert st in ("splitting", "excluded")      # waiting in ScanSplitter, or split already (auto approval)
    finally:
        fake.close()


def test_move_sorted_file_by_name(env):  # noqa: F811
    c, t, add, stack = env
    fid, path = add("documents", "Family/letters/note.pdf", content=b"pdf")
    t.db.commit()
    res = byname.find(c, "note.pdf")
    assert [e["kind"] for e in res["found"]] == ["sorted"]
    out = byname.move(c, [{"kind": "sorted", "id": fid, "dest": "quarantine/uncertain"}])
    assert out["moved"] == 1
    assert (stack / "sorted/quarantine/uncertain/src/Family/letters" / path.name).exists()
