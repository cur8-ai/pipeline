"""0.14.0 #11 Step 5: damage check, enhance + score, description, faces and the People tab, final write -
with fake cur8-enhance and Ollama servers."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from imagepipe.manifest import Manifest
from imagepipe.phase2.run import run_phase2
from imagepipe.step5 import ops
from imagepipe.step5.config import Step5Config
from imagepipe.tools import EnhanceTool, OllamaTool, ToolsConfig
from tests.test_phase2 import exif_set, make_cfg
from tests.test_phase3 import picture, save

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed")
FACE = [0.30, 0.30, 0.25, 0.30]   # where the fake finds a face in every picture (top-left x, y, w, h)


class FakeEnhance:
    """cur8-enhance + Ollama in one: enhanced pictures score 70, everything else 50; a face's fingerprint comes
    from the colour of the picture's top-left corner (the same mark = the same person)."""

    def __init__(self, ollama: dict | None = None):
        self.made: set[str] = set()
        self.calls: dict[str, int] = {}
        self.options: list[dict] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/health":
                    return self.send({"ok": True, "device": "cuda", "loaded": [], "can": {"spandrel": True},
                                      "gpu": {"name": "Fake GPU", "total_mb": 16000, "free_mb": 12000}})
                if self.path == "/api/tags":
                    return self.send({"models": [{"name": "fake-vl"}]})
                self.send({}, 404)

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                fake.calls[self.path] = fake.calls.get(self.path, 0) + 1
                if self.path == "/score":
                    return self.send({"scores": [70.0 if hashlib.sha1(base64.b64decode(b)).hexdigest() in fake.made
                                                 else 50.0 for b in data["images"]]})
                if self.path == "/enhance":
                    im = Image.open(io.BytesIO(base64.b64decode(data["image"]))).convert("RGB")
                    im.putpixel((im.size[0] - 1, im.size[1] - 1), (255, 255, 255))
                    buf = io.BytesIO()
                    im.save(buf, "PNG" if data.get("format") == "png" else "JPEG", quality=95)
                    fake.made.add(hashlib.sha1(buf.getvalue()).hexdigest())
                    return self.send({"image": base64.b64encode(buf.getvalue()).decode(), "steps": ["fake"]})
                if self.path == "/faces":
                    im = Image.open(io.BytesIO(base64.b64decode(data["image"]))).convert("RGB")
                    r, g, b = im.getpixel((3, 3))
                    v = np.array([r, g, b, 1.0, 0, 0, 0, 0], np.float32)
                    v = np.round(v / 32.0)  # tolerant of JPEG noise
                    v = (v / np.linalg.norm(v)).tolist()
                    return self.send({"faces": [{"box": FACE, "score": 0.99, "emb": v}], "width": im.size[0],
                                      "height": im.size[1]})
                if self.path == "/unload":
                    return self.send({"ok": True})
                if self.path == "/api/generate":
                    if "prompt" not in data:  # keep_alive 0
                        return self.send({})
                    fake.options.append(data.get("options") or {})
                    if ollama == "loop":
                        return self.send({"error": "token repeat limit reached"}, 500)
                    return self.send({"response": json.dumps(ollama or {
                        "description": "Two people on a beach at sunset", "tags": ["beach", "Sunset", "people"],
                        "document": False, "accidental": False})})
                self.send({}, 404)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


def setup5(tmp_path, monkeypatch, ollama=None, **s5):
    cfg, stack = make_cfg(tmp_path, monkeypatch)
    fake = FakeEnhance(ollama)
    cfg.tools = ToolsConfig(enhance=EnhanceTool(url=fake.url), ollama=OllamaTool(url=fake.url, model="fake-vl"))
    cfg.step5 = Step5Config(**s5)
    cfg.endpoints_move_list = None
    return cfg, stack, fake


def finish_steps_3_4(cfg) -> list[str]:
    """Mark the phase 2 batches as done by Steps 3 and 4 (their own tests cover them)."""
    from imagepipe.phase3.run import p3_schema
    from imagepipe.phase4.run import p4_schema

    m = Manifest(cfg.manifest, cfg.tz)
    p3_schema(m.db)
    p4_schema(m.db)
    names = [r[0] for r in m.db.execute("SELECT DISTINCT batch FROM files WHERE batch IS NOT NULL")]
    for b in names:
        m.db.execute("INSERT OR REPLACE INTO p3_batches (name, status) VALUES (?, 'done')", (b,))
        m.db.execute("INSERT OR REPLACE INTO p4_batches (name, status) VALUES (?, 'done')", (b,))
    m.db.commit()
    m.close()
    return names


def read(path, *tags):
    import subprocess

    out = subprocess.run(["exiftool", "-j", "-struct", *tags, str(path)], capture_output=True, text=True).stdout
    return json.loads(out)[0]


def rows(cfg):
    m = Manifest(cfg.manifest, cfg.tz)
    try:
        return {Path(r["rel_path"]).name: dict(r) for r in m.db.execute("SELECT * FROM files")}
    finally:
        m.close()


@needs_exiftool
def test_step5_end_to_end_with_people_tab(tmp_path, monkeypatch):
    from imagepipe.step5.run import people_act, people_listing, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch)
    try:
        img = stack / "sorted" / "images" / "trip"
        save(picture(500, mark=(250, 30, 30)), img / "a.jpg", date="2015:06:14 10:00:00")   # Jonathan, named
        save(picture(501, mark=(250, 30, 30)), img / "b.jpg", date="2015:06:14 11:00:00")   # Jonathan again
        save(picture(502, mark=(30, 30, 250)), img / "c.jpg", date="2015:06:14 12:00:00")   # someone unknown
        exif_set(img / "a.jpg", "-XMP-dc:Description=Grandad's birthday",
                 "-XMP-mwg-rs:RegionInfo={AppliedToDimensions={W=1200,H=900,Unit=pixel},RegionList=[{Name=Jonathan "
                 "James,Type=Face,Area={X=0.425,Y=0.45,W=0.25,H=0.3,Unit=normalized}}]}")
        # a damaged picture: its lower part is decoder grey
        bad = np.asarray(picture(503)).copy()
        bad[300:] = 128
        save(Image.fromarray(bad), img / "d.jpg", date="2015:06:14 13:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        res = run_step5(cfg, count=None)
        assert res["status"] == "finished", res
        r = rows(cfg)
        assert r["d.jpg"]["excluded_reason"].startswith("10-corrupt")
        assert res["stats"].get("enhance:enhanced") == 3                  # score 50 -> 70: kept automatically
        assert len(list((stack / "sorted" / "excluded" / "16-enhance-not-chosen").glob("*.jpg"))) == 3
        # a and b are finished (Jonathan named / auto-tagged); c waits for a name
        m = Manifest(cfg.manifest, cfg.tz)
        fin = {fid: (fa, fd) for fid, fa, fd in m.db.execute("SELECT file_id, final_at, faces_at FROM p5_files")}
        states = {fid: st for fid, st in m.db.execute("SELECT file_id, state FROM p5_faces")}
        bstat = m.db.execute("SELECT status FROM p5_batches").fetchone()[0]
        m.close()
        assert states[r["a.jpg"]["id"]] == "named" and states[r["b.jpg"]["id"]] == "auto"
        assert states[r["c.jpg"]["id"]] == "pending" and bstat == "waiting"
        assert fin[r["a.jpg"]["id"]][0] and fin[r["b.jpg"]["id"]][0] and not fin[r["c.jpg"]["id"]][0]
        a = read(r["a.jpg"]["current_path"], "-XMP-dc:Description", "-XMP-dc:Subject", "-XMP-mwg-rs:RegionInfo",
                 "-XMP-lr:HierarchicalSubject", "-XMP-dc:Identifier")
        assert a["Description"] == ("Grandad's birthday | AI: Two people on a beach at sunset | "
                                    "People: Jonathan James")
        assert {"beach", "sunset", "people", "ai/described"} <= set(a["Subject"])
        assert a["RegionInfo"]["RegionList"][0]["Name"] == "Jonathan James"
        assert "People|Jonathan James" in a["HierarchicalSubject"]
        assert a["Identifier"] == r["a.jpg"]["pipeline_id"]
        b = read(r["b.jpg"]["current_path"], "-XMP-dc:Description")
        assert b["Description"] == "AI: Two people on a beach at sunset | People: Jonathan James"
        # the People tab: c's face is an unknown group; name it, give Jonathan families, run again
        lst = people_listing(cfg, "groups")
        assert lst["counts"]["groups"] == 1 and lst["counts"]["photos_waiting"] == 1
        g = lst["items"][0]
        people_act(cfg, {"action": "name", "group": g["group"], "name": "Tonia"})
        jj = next(p for p in people_listing(cfg, "groups")["people"] if p["name"] == "Jonathan James")
        people_act(cfg, {"action": "families", "person": jj["id"], "families": ["James Family", "Duganzich Family"]})
        res = run_step5(cfg, count=None)
        m = Manifest(cfg.manifest, cfg.tz)
        bstat = m.db.execute("SELECT status FROM p5_batches").fetchone()[0]
        m.close()
        assert bstat == "done"
        c = read(r["c.jpg"]["current_path"], "-XMP-dc:Description", "-XMP-mwg-rs:RegionInfo")
        assert c["Description"].endswith("People: Tonia") and c["RegionInfo"]["RegionList"][0]["Name"] == "Tonia"
        a = read(r["a.jpg"]["current_path"], "-XMP-dc:Subject", "-XMP-lr:HierarchicalSubject", "-XMP-dc:Description")
        assert {"James Family", "Duganzich Family"} <= set(a["Subject"])
        assert "Families|James Family" in a["HierarchicalSubject"]
        assert a["Description"].count("AI:") == 1 and a["Description"].count("People:") == 1   # rewritten, not added
        assert fake.calls.get("/unload", 0) >= 2
    finally:
        fake.close()


@needs_exiftool
def test_viewer_cards_ignore_and_unnamed_and_quality(tmp_path, monkeypatch):
    """Manual check: every enhancement goes to the viewer; Keep both makes a photo of its own. Ignore face leaves
    the area out; Leave unnamed writes it without a name. A low score after enhancement = a blurry card."""
    from imagepipe.phase3 import decisions
    from imagepipe.phase3.run import list_reviews
    from imagepipe.step5.run import people_act, people_listing, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, manual_check=True, blurry_score=60.0)
    try:
        img = stack / "sorted" / "images" / "v"
        save(picture(510, mark=(30, 250, 30)), img / "x.jpg", date="2015:06:14 10:00:00")
        save(picture(511, mark=(250, 250, 30)), img / "y.jpg", date="2015:06:14 11:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        run_step5(cfg, count=None)
        cards = list_reviews(cfg, "pending", rtype="enhance")["items"]
        assert len(cards) == 2 and all(c["detail"]["recommend"] == "enhanced" for c in cards)
        r = rows(cfg)
        cx = next(c for c in cards if c["file"]["id"] == r["x.jpg"]["id"])
        cy = next(c for c in cards if c["file"]["id"] == r["y.jpg"]["id"])
        decisions.save(cfg, "reviews", [{"id": cx["id"], "choice": "both"}, {"id": cy["id"], "choice": "original"}])
        assert decisions.process(cfg, "reviews", rtype="enhance")["failed"] == 0
        r = rows(cfg)
        assert sum(1 for k in r if "#enhanced-" in r[k]["rel_path"]) == 1          # the enhanced copy of x
        groups = people_listing(cfg, "groups")["items"]
        faces = [f for g in groups for f in g["faces"]]
        by_file = {f["file_id"]: f["id"] for f in faces}
        people_act(cfg, {"action": "ignore", "faces": [by_file[r["x.jpg"]["id"]]]})
        people_act(cfg, {"action": "unnamed", "faces": [by_file[r["y.jpg"]["id"]]]})
        run_step5(cfg, count=None)
        # y kept its original: score 50 < 60 -> blurry card
        q = list_reviews(cfg, "pending", rtype="quality")["items"]
        assert [c["file"]["id"] for c in q] == [r["y.jpg"]["id"]]
        decisions.save(cfg, "reviews", [{"id": q[0]["id"], "choice": "keep"}])
        decisions.process(cfg, "reviews", rtype="quality")
        run_step5(cfg, count=None)
        x = read(r["x.jpg"]["current_path"], "-XMP-mwg-rs:RegionInfo")
        y = read(r["y.jpg"]["current_path"], "-XMP-mwg-rs:RegionInfo", "-XMP-dc:Subject")
        assert "RegionInfo" not in x or not x["RegionInfo"].get("RegionList")       # ignored: no area
        assert y["RegionInfo"]["RegionList"] and "Name" not in y["RegionInfo"]["RegionList"][0]
        assert "quality/blurry" in y["Subject"]
    finally:
        fake.close()


@needs_exiftool
def test_document_moves_and_enhance_test(tmp_path, monkeypatch):
    from imagepipe.step5.run import run_enhance_test, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, ollama={"description": "A typed letter", "tags": ["letter"],
                                                             "document": True, "accidental": False})
    try:
        img = stack / "sorted" / "images" / "p"
        save(picture(520), img / "letter.jpg", date="2015:06:14 10:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        t = run_enhance_test(cfg, 5)
        assert t["results"] == {"enhanced": 1} and Path(t["report"]).is_file()
        assert rows(cfg)["letter.jpg"]["status"] == "processed"                     # the test changes nothing
        run_step5(cfg, count=None)
        r = rows(cfg)["letter.jpg"]
        assert r["excluded_reason"].startswith("quarantine-document-possible")
        assert "document-possible" in r["current_path"]
        assert "document/possible" in read(r["current_path"], "-XMP-dc:Subject")["Subject"]
    finally:
        fake.close()


def test_caption_parts_and_damage_and_config():
    from imagepipe.config import ConfigError
    from imagepipe.step5.config import parse_step5

    assert ops.split_caption("Mine | AI: a dog | People: A, B") == ("Mine", "a dog", "A, B")
    assert ops.split_caption("AI: a dog") == ("", "a dog", "")
    assert ops.split_caption("People: A") == ("", "", "A")
    assert ops.compose_caption("", "", ["A"]) == "People: A"
    assert ops.compose_caption("Mine", "a dog", []) == "Mine | AI: a dog"
    with pytest.raises(ConfigError):
        parse_step5({"face_auto": 1.5})
    with pytest.raises(ConfigError):
        parse_step5({"nope": 1})
    assert parse_step5({"face_auto": 0.7}).face_auto == 0.7


def test_damage_check(tmp_path):
    from imagepipe.step5.corrupt import damaged_share

    im = picture(530)
    im.save(tmp_path / "ok.jpg", quality=90)
    assert damaged_share(tmp_path / "ok.jpg")[0] < 5
    a = np.asarray(im).copy()
    a[300:] = a[299]                       # smeared lower two thirds
    Image.fromarray(a).save(tmp_path / "smear.jpg", quality=90)
    assert damaged_share(tmp_path / "smear.jpg")[0] > 50
    sky = np.zeros((900, 1200, 3), np.uint8)
    sky[:] = (120, 170, 230)               # a plain sky isn't damage
    sky[600:] = np.asarray(im)[600:]
    Image.fromarray(sky).save(tmp_path / "sky.jpg", quality=90)
    assert damaged_share(tmp_path / "sky.jpg")[0] < 5
    data = (tmp_path / "ok.jpg").read_bytes()
    (tmp_path / "cut.jpg").write_bytes(data[:len(data) // 3])
    share, why = damaged_share(tmp_path / "cut.jpg")
    assert share > 50 and "ends early" in why


def test_gpu_turn_waits_for_another_job(tmp_path, capsys):
    import time

    from imagepipe.step5.gpu import gpu_turn, holder

    class C:
        manifest = tmp_path / "m.db"

    order = []

    def other():
        with gpu_turn(C, "Step 3 Cleanup", poll=0.05):
            order.append("other in")
            time.sleep(0.4)
            order.append("other out")

    t = threading.Thread(target=other)
    t.start()
    time.sleep(0.1)
    assert holder(C).startswith("Step 3 Cleanup")
    with gpu_turn(C, "Step 5 enhance", poll=0.05):
        order.append("mine")
    t.join()
    assert order == ["other in", "other out", "mine"]
    assert "waiting for GPU" in capsys.readouterr().err


def test_enhance_server_handler():
    """The cur8-enhance HTTP layer with a stand-in backend (the real models need a GPU)."""
    import sys
    import urllib.request

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "enhance"))
    try:
        import server as es
    finally:
        sys.path.pop(0)

    class B:
        device = "cpu"

        def health(self):
            return {"ok": True, "device": "cpu", "gpu": None, "loaded": [], "can": {}}

        def score(self, ims):
            return [42.0 for _ in ims]

        def enhance(self, im, restore, upscale):
            return es.sharpen(es.auto_levels(im)), ["auto-levels", "sharpen"]

        def faces(self, im):
            return {"faces": [], "width": im.size[0], "height": im.size[1]}

        def unload(self):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), es.make_handler(B()))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        buf = io.BytesIO()
        picture(540, size=(300, 200)).save(buf, "JPEG")
        b64 = base64.b64encode(buf.getvalue()).decode()

        def post(path, body):
            req = urllib.request.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())

        assert post("/score", {"images": [b64]})["scores"] == [42.0]
        out = post("/enhance", {"image": b64, "restore": False, "upscale": False})
        assert out["steps"] == ["auto-levels", "sharpen"] and Image.open(io.BytesIO(base64.b64decode(out["image"])))
        assert post("/faces", {"image": b64})["width"] == 300
        assert post("/unload", {})["ok"]
    finally:
        srv.shutdown()


# -- 0.14.1 ----------------------------------------------------------------------------------------------------------
def test_preflight_stops_before_anything(tmp_path, monkeypatch):
    """#15: enhancement on and cur8-enhance not set up -> Step 5 doesn't start and no batch is marked done."""
    from imagepipe.step5.run import run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch)
    try:
        save(picture(500), stack / "sorted" / "images" / "p" / "a.jpg", date="2010:01:02 10:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        cfg.tools.enhance = None
        res = run_step5(cfg, count=None)
        assert res["status"] == "stopped" and "cur8-enhance" in res["why"] and res["batches"] == []
        cfg.tools = ToolsConfig(enhance=EnhanceTool(url=fake.url), ollama=OllamaTool(url="http://127.0.0.1:9",
                                                                                     model="x"))
        res = run_step5(cfg, count=None)
        assert res["status"] == "stopped" and "Ollama" in res["why"]
        m = Manifest(cfg.manifest, cfg.tz)
        ops.schema(m.db)
        assert m.db.execute("SELECT COUNT(*) FROM p5_batches").fetchone()[0] == 0
        m.close()
    finally:
        fake.close()


@needs_exiftool
@pytest.mark.parametrize("answer", [{"description": "", "tags": []}, "loop"])
def test_bad_description_is_an_error_for_that_photo(tmp_path, monkeypatch, answer):
    """#17 #21: an empty answer or an Ollama error is retried once, then recorded against the photo; the run goes
    on, the photo isn't marked described, and the answer length / repeats are capped."""
    from imagepipe.step5.run import run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, ollama=answer, enhance=False, faces=False)
    try:
        save(picture(500), stack / "sorted" / "images" / "p" / "a.jpg", date="2010:01:02 10:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        res = run_step5(cfg, count=None)
        assert res["status"] == "finished" and res["stats"].get("errors", 0) >= 1
        assert len(fake.options) == 2 and fake.options[0]["num_predict"] > 0 and fake.options[0]["repeat_penalty"] > 1
        m = Manifest(cfg.manifest, cfg.tz)
        r = m.db.execute("SELECT described_at, note FROM p5_files").fetchone()
        m.close()
        assert r[0] is None and "describe" in r[1]
    finally:
        fake.close()


@needs_exiftool
def test_final_write_twice_and_redo(tmp_path, monkeypatch):
    """#18: a final write with nothing to change is done; #16: Redo adds what a batch missed and keeps the rest."""
    from imagepipe.step5.run import batch_summary, people_act, people_listing, run_redo, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, enhance=False, faces=False)
    try:
        save(picture(500), stack / "sorted" / "images" / "p" / "a.jpg", date="2010:01:02 10:00:00")
        run_phase2(cfg)
        names = finish_steps_3_4(cfg)
        run_step5(cfg, count=None)
        cfg.step5 = Step5Config()                       # enhancement and faces switched on afterwards
        summ = batch_summary(cfg)
        assert [b["name"] for b in summ] == names and summ[0]["missing"] and summ[0]["enhanced"] == 0
        assert summ[0]["written"] == 1 and summ[0]["described"] == 1
        res = run_redo(cfg, names + ["no-such-batch"])
        assert res["status"] == "finished" and res["batches"] == names
        after = batch_summary(cfg)[0]
        assert after["faces"] == 1 and after["enhanced"] == 1 and not after["missing"] and after["failed"] == 0
        assert after["written"] == 0                    # its new face waits on the People tab
        people_act(cfg, {"action": "unnamed", "faces": [people_listing(cfg, "groups")["items"][0]["faces"][0]["id"]]})
        run_step5(cfg, count=None)                      # the next run finishes it
        assert batch_summary(cfg)[0]["written"] == 1
        n_enh = fake.calls.get("/enhance", 0)
        res = run_redo(cfg, names)                      # again: the same file, nothing new to write
        assert res["stats"].get("errors", 0) == 0 and fake.calls.get("/enhance", 0) == n_enh
        assert batch_summary(cfg)[0]["written"] == 1
    finally:
        fake.close()


def test_face_tie_and_unexpected_error_never_stop_the_run(tmp_path, monkeypatch):
    """0.14.2: two faces equally overlapping one face didn't compare (TypeError); and any unexpected error in one photo
    is recorded against it while the run carries on."""
    from imagepipe.step5.run import Step5, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, describe=False, faces=False)
    try:
        p = Step5(cfg)
        try:
            e = [1.0, 0, 0, 0]
            monkeypatch.setattr(p.enh, "faces", lambda data: [{"box": FACE, "emb": e}] if data == b"a" else
                                [{"box": [0.9, 0.9, 0.05, 0.05], "emb": e}, {"box": [0.0, 0.9, 0.05, 0.05], "emb": e}])
            assert p.face_sim(b"a", b"b") == 0.0                       # tie at no overlap: face not found again
        finally:
            p.close()
        img = stack / "sorted" / "images" / "p"
        save(picture(530), img / "a.jpg", date="2011:03:04 10:00:00")
        save(picture(531), img / "b.jpg", date="2011:03:04 11:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        calls = []

        def boom(self, f):
            calls.append(f["id"])
            if len(calls) == 1:
                raise TypeError("something unexpected")
            return "done"

        monkeypatch.setattr(Step5, "enhance_one", boom)
        res = run_step5(cfg, count=None)
        assert res["status"] == "finished" and len(calls) == 2 and res["stats"]["errors"] == 1
        m = Manifest(cfg.manifest, cfg.tz)
        notes = [r[0] for r in m.db.execute("SELECT note FROM p5_files WHERE note IS NOT NULL")]
        m.close()
        assert any("TypeError" in n for n in notes)
    finally:
        fake.close()


@needs_exiftool
def test_face_click_shows_whole_photo_outlined(tmp_path, monkeypatch):
    """0.15.0 #29: facephoto=<id> is the whole upright photo with that face's box drawn (yellow), not the crop."""
    from imagepipe.step5.run import people_listing, run_step5
    from imagepipe.web.server import App

    cfg, stack, fake = setup5(tmp_path, monkeypatch, describe=False)
    try:
        save(picture(540, mark=(30, 30, 250)), stack / "sorted" / "images" / "p" / "a.jpg", date="2012:05:06 10:00:00")
        run_phase2(cfg)
        finish_steps_3_4(cfg)
        run_step5(cfg, count=None)
        face = people_listing(cfg, "groups")["items"][0]["faces"][0]["id"]
        app = App(cfg.path)
        whole = Image.open(io.BytesIO(app.thumb_of("facephoto", face, 1080)))
        crop = Image.open(io.BytesIO(app.thumb_of("face", face, 1080)))
        w, h = whole.size
        assert w > crop.size[0] and abs(w / h - 4 / 3) < 0.05            # the whole photo, its own shape
        row, x = int((FACE[1] + FACE[3] / 2) * h), int(FACE[0] * w)
        px = [whole.getpixel((i, row)) for i in range(x - 12, x + 4)]
        assert any(r > 200 and g > 160 and b < 90 for r, g, b in px)    # the yellow outline at the face's left edge
    finally:
        fake.close()


@needs_exiftool
def test_stacks_backfill_keyword_and_process(tmp_path, monkeypatch):
    """0.15.0 #34: pairs kept as different photos become stacks (A+B, B+C -> one stack); the back-fill writes
    stack/S... into photos Step 5 has written; new decisions join stacks; Process stacks merges a picture after all."""
    from imagepipe import stacks
    from imagepipe.phase3.run import record_not_same, review_actor
    from imagepipe.step5.run import run_redo, run_step5

    cfg, stack, fake = setup5(tmp_path, monkeypatch, enhance=False, faces=False, describe=False)
    try:
        img = stack / "sorted" / "images" / "s"
        for i in range(4):
            save(picture(560 + i), img / f"p{i}.jpg", date=f"2013:02:0{i + 1} 10:00:00")
        run_phase2(cfg)
        names = finish_steps_3_4(cfg)
        run_step5(cfg, count=None)
        r = rows(cfg)
        ids = [r[k]["id"] for k in sorted(r)]
        m = Manifest(cfg.manifest, cfg.tz)
        for a, b in ((ids[0], ids[1]), (ids[1], ids[2])):  # decisions from before 0.15.0
            m.db.execute("INSERT INTO not_same (a_id, b_id, created_at) VALUES (?, ?, ?)", (a, b, m.now()))
        m.db.commit()
        m.close()
        res = stacks.backfill(cfg)
        assert (res["stacks"], res["photos"], res["written"], res["failed"]) == (1, 3, 3, 0)
        for k in sorted(r)[:3]:
            assert "stack/S000001" in read(rows(cfg)[k]["current_path"], "-XMP-dc:Subject")["Subject"]
        assert "Subject" not in read(rows(cfg)[sorted(r)[3]]["current_path"], "-XMP-dc:Subject") or \
            "stack/S000001" not in read(rows(cfg)[sorted(r)[3]]["current_path"], "-XMP-dc:Subject")["Subject"]
        p = review_actor(cfg)
        record_not_same(p, [ids[2], ids[3]])                 # a new decision joins the stack
        p.m.db.commit()
        p.close()
        run_redo(cfg, names)                                 # the final write adds it, once
        subj = read(rows(cfg)[sorted(r)[3]]["current_path"], "-XMP-dc:Subject")["Subject"]
        subj = subj if isinstance(subj, list) else [subj]
        assert subj.count("stack/S000001") == 1
        m = Manifest(cfg.manifest, cfg.tz)
        lst = stacks.listing(m.db)
        m.close()
        assert lst["total"] == 1 and len(lst["items"][0]["photos"]) == 4
        stacks.act(cfg, {"stack": 1, "choices": {str(ids[1]): "merge"}, "album": "Feb 2013"})
        assert stacks.process(cfg)["done"] == 1
        assert rows(cfg)[sorted(r)[1]]["status"] == "excluded"
        m = Manifest(cfg.manifest, cfg.tz)
        lst = stacks.listing(m.db)
        m.close()
        assert len(lst["items"][0]["photos"]) == 3 and lst["items"][0]["album"] == "Feb 2013"
    finally:
        fake.close()
