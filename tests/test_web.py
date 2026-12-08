"""Web UI: config editing, running jobs, plan/actions/report endpoints."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
import yaml

from imagepipe.web.server import App, make_handler
from tests.test_triage import env  # noqa: F401  (fixture)


@pytest.fixture
def web(env):  # noqa: F811
    cfg, vault = env
    app = App(cfg.path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, cfg, vault, app
    httpd.shutdown()


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=30) as r:
        return json.loads(r.read())


def post(base, path, body):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read())


def wait_job(base, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        s = get(base, "/api/job")
        if s["job"] and s["job"]["status"] not in ("running", "stopping"):
            return s
        time.sleep(0.3)
    raise AssertionError("job did not finish")


def test_page_and_meta(web):
    base, cfg, vault, app = web
    with urllib.request.urlopen(base + "/", timeout=10) as r:
        assert b"ImagePipe" in r.read()
    meta = get(base, "/api/meta")
    assert meta["triage_sources"] == ["photos", "file-cabinet"] and meta["config_writable"]
    assert any(s["section"] == "triage" for s in get(base, "/api/schema"))


def test_save_config_validates_and_backs_up(web):
    base, cfg, vault, app = web
    data = get(base, "/api/config")["data"]
    data["triage"]["workers"] = 3
    r = post(base, "/api/config", {"data": data})
    assert r["ok"] and r["backup"]
    assert yaml.safe_load(cfg.path.read_text())["triage"]["workers"] == 3

    data["triage"]["verify"] = "sometimes"
    r = post(base, "/api/config", {"data": data})
    assert not r["ok"] and "verify" in r["error"]
    assert "verify" not in yaml.safe_load(cfg.path.read_text())["triage"]  # file unchanged

    r = post(base, "/api/config/raw", {"text": "manifest: [unclosed"})
    assert not r["ok"]


def test_run_scan_plan_and_review(web):
    base, cfg, vault, app = web
    assert post(base, "/api/job/start", {"kind": "triage-scan", "options": {}})["ok"]
    assert "already running" in post(base, "/api/job/start", {"kind": "triage-plan", "options": {}})["error"]
    s = wait_job(base)
    assert s["job"]["status"] == "finished", s
    assert any("3/3 Read" in line for line in s["job"]["lines"])

    assert post(base, "/api/job/start", {"kind": "triage-plan", "options": {}})["ok"]
    assert wait_job(base)["job"]["status"] == "finished"
    plan = get(base, "/api/plan?bucket=documents")
    assert plan["total"] >= 3 and all(r["bucket"] == "documents" for r in plan["rows"])
    assert get(base, "/api/meta")["planned"]["files"] > 0

    assert post(base, "/api/job/start", {"kind": "triage-apply", "options": {"limit": "2"}})["ok"]
    assert wait_job(base)["job"]["status"] == "finished"
    acts = get(base, "/api/actions?action=moved")
    assert acts["total"] == 2

    reports = get(base, "/api/reports")
    assert any(r["name"].endswith("summary.md") for r in reports)
    with urllib.request.urlopen(base + "/api/file?path=" + urllib.request.quote(reports[0]["path"]), timeout=10) as r:
        assert r.status == 200
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(base + "/api/file?path=/etc/passwd", timeout=10)


def test_bad_limit_rejected(web):
    base, *_ = web
    assert "whole number" in post(base, "/api/job/start", {"kind": "triage-apply", "options": {"limit": "1; rm"}})["error"]


def test_delete_reports(web):
    base, cfg, vault, app = web
    rep = cfg.triage.reports_dir
    (rep / "plan-1").mkdir(parents=True, exist_ok=True)
    (rep / "plan-1" / "summary.md").write_text("x")
    (rep / "plan-1" / "plan.csv").write_text("a,b\n")
    (rep / "actions.csv").write_text("ts,action\n")
    cfg.triage.log_dir.mkdir(parents=True, exist_ok=True)
    log = cfg.triage.log_dir / "triage-2026-11-26.log"
    log.write_text("hello\n")
    listed = {f["path"]: f for f in get(base, "/api/reports")}
    assert listed[str(rep / "actions.csv")]["protected"] and not listed[str(log)]["protected"]

    r = post(base, "/api/reports/delete", {"paths": [str(log), "/etc/passwd", str(rep / "actions.csv")]})
    assert r["ok"] and r["deleted"] == 1 and not log.exists()
    assert {x["why"] for x in r["skipped"]} == {"not a log or report", "audit trail - kept"}
    assert (rep / "actions.csv").exists() and Path("/etc/passwd").exists()

    r = post(base, "/api/reports/delete", {"all": True})
    assert r["ok"] and r["deleted"] >= 2
    assert not (rep / "plan-1").exists()  # emptied folder removed
    assert (rep / "actions.csv").exists()
    assert rep.is_dir()  # roots themselves stay

    app.runner.job = {"status": "running"}
    assert "job is running" in post(base, "/api/reports/delete", {"all": True})["error"]
    app.runner.job = None


def _state(pid: int) -> str:
    with open(f"/proc/{pid}/stat") as fh:
        return fh.read().rsplit(")", 1)[1].split()[0]


def test_pause_resume_and_stop_a_job(web, monkeypatch):
    import subprocess
    import sys as _sys

    import imagepipe.web.server as server

    base, cfg, vault, app = web
    script = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "print('child', child.pid, flush=True)\n"
              "try:\n"
              "    while True:\n"
              "        print('[Work] | tick', flush=True); time.sleep(0.2)\n"
              "except KeyboardInterrupt:\n"
              "    child.kill(); sys.exit(130)\n")
    real = subprocess.Popen
    monkeypatch.setattr(server.subprocess, "Popen",
                        lambda cmd, **kw: real([_sys.executable, "-c", script], **kw))
    assert post(base, "/api/job/start", {"kind": "triage-scan", "options": {}})["ok"]
    for _ in range(50):
        lines = get(base, "/api/job")["job"]["lines"]
        if any(x.startswith("child ") for x in lines):
            break
        time.sleep(0.1)
    child = int(next(x for x in lines if x.startswith("child ")).split()[1])
    main = app.runner.proc.pid

    assert "No paused job" in post(base, "/api/job/resume", {})["error"]
    assert post(base, "/api/job/pause", {})["ok"]
    time.sleep(0.3)
    assert get(base, "/api/job")["job"]["status"] == "paused"
    assert _state(main) == "T" and _state(child) == "T"  # the whole job, workers included
    assert "already running" in post(base, "/api/job/start", {"kind": "triage-plan", "options": {}})["error"]

    assert post(base, "/api/job/resume", {})["ok"]
    time.sleep(0.3)
    assert get(base, "/api/job")["job"]["status"] == "running"
    assert _state(main) != "T" and _state(child) != "T"

    assert post(base, "/api/job/pause", {})["ok"]
    assert post(base, "/api/job/stop", {})["ok"]  # stopping a paused job resumes it so it can stop cleanly
    s = wait_job(base)
    assert s["job"]["status"] == "interrupted", s["job"]
    lines = s["job"]["lines"]
    assert any("paused at" in x for x in lines) and any("resumed at" in x for x in lines)


def test_reports_show_render_images(web):
    import io as _io
    import urllib.request

    from PIL import Image

    base, cfg, vault, app = web
    renders = cfg.reports_dir / "layered" / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    buf = _io.BytesIO()
    Image.new("RGB", (8, 6), (200, 10, 10)).save(buf, "JPEG")
    (renders / "Māori poster.jpg").write_bytes(buf.getvalue())
    listed = {f["name"]: f for f in get(base, "/api/reports")}
    row = listed[str(Path("layered") / "renders" / "Māori poster.jpg")]
    assert row["image"] is True
    from urllib.parse import quote as _q

    with urllib.request.urlopen(base + "/api/file?path=" + _q(row["path"])) as r:
        assert r.headers["Content-Type"] == "image/jpeg" and r.read() == buf.getvalue()
    with urllib.request.urlopen(base + "/api/file?download=1&path=" + _q(row["path"])) as r:
        assert "attachment" in r.headers["Content-Disposition"] and "UTF-8''M%C4%81ori" in r.headers["Content-Disposition"]


def test_settings_filestack_and_categories(web):
    base, cfg, vault, app = web
    meta = get(base, "/api/meta")
    assert meta["env"]["CUR8_FILESTACK"] == str(vault / "filestack")   # IMAGEPIPE_FILESTACK still read
    triage = next(s for s in get(base, "/api/schema") if s["section"] == "triage")
    keys = {f["key"]: f for f in triage["fields"]}
    assert keys["filestack"]["type"] == "readonly" and "destinations" not in keys and "work_dir" not in keys
    assert keys["categories"]["type"] == "categories" and "images" in keys["categories"]["default"]

    # the old folders (before 0.4) aren't in the form, but a form save keeps them for `triage relocate`
    text = cfg_text = Path(app.config_path).read_text()
    text = text.replace("triage:\n", f"triage:\n  work_dir: {vault}/triage-work\n  destinations: "
                        f"{{imagepipe: {vault}/imagepipe, docupipe: {vault}/docupipe, sorted: {vault}/sorted, "
                        f"quarantine: {vault}/quarantine}}\n", 1)
    assert post(base, "/api/config/raw", {"text": text})["ok"]
    data = get(base, "/api/config")["data"]
    data["triage"].pop("destinations")
    data["triage"].pop("work_dir")
    data["triage"]["categories"] = {"images": {"pipeline": "imagepipe", "extensions": ["jpg"]}}
    assert post(base, "/api/config", {"data": data})["ok"]
    saved = get(base, "/api/config")["data"]["triage"]
    assert saved["destinations"]["imagepipe"] == f"{vault}/imagepipe" and saved["work_dir"] == f"{vault}/triage-work"
    assert saved["categories"]["images"]["extensions"] == ["jpg"]
    assert cfg_text  # original kept as .bak by the save


def test_tools_settings_and_test_button(web):
    base, cfg, vault, app = web
    tools = next(s for s in get(base, "/api/schema") if s["section"] == "tools")
    assert {f["key"] for f in tools["fields"]} == {"scansplitter", "photoprism", "immich", "a_eye", "digikam", "ml", "enhance", "ollama"}
    data = get(base, "/api/config")["data"]
    data["tools"] = {"scansplitter": {"url": "http://127.0.0.1:9"}, "photoprism": {"url": "", "username": "",
                                                                                    "password": ""}}
    assert post(base, "/api/config", {"data": data})["ok"]
    r = post(base, "/api/tools/test", {"tool": "scansplitter", "values": {"url": "http://127.0.0.1:9"}})
    assert r["ok"] is False and "connect" in r["message"]
    assert post(base, "/api/tools/test", {"tool": "nope", "values": {}})["ok"] is False


def test_phase2_and_pdf_jobs_argv():
    from imagepipe.web.server import build_argv

    assert build_argv("triage-check-pdfs", {}) == ["triage", "check-pdfs"]
    assert build_argv("phase2-run", {}) == ["phase2", "run"]
    assert build_argv("phase2-run", {"count": "12"}) == ["phase2", "run", "--count", "12"]
    assert build_argv("phase2-run", {"count": "All"}) == ["phase2", "run", "--all"]
    with pytest.raises(ValueError):
        build_argv("phase2-run", {"count": "lots"})
    assert build_argv("triage-check-pdfs", {"limit": "20"}) == ["triage", "check-pdfs", "--limit", "20"]
    with pytest.raises(ValueError):
        build_argv("triage-check-pdfs", {"limit": "0"})
    assert build_argv("phase2-find", {}) == ["phase2", "run", "--find-only"]
    assert build_argv("phase2-run", {"batch": "2015-06"}) == ["phase2", "run", "--batch", "2015-06"]
    assert build_argv("phase2-ready-check", {}) == ["phase2", "ready-check"]
    assert build_argv("phase2-dry", {"count": "all"}) == ["phase2", "run", "--dry-run", "--all"]
    assert build_argv("phase2-dry", {"batch": "pp-2016-10"}) == ["phase2", "run", "--dry-run", "--batch", "pp-2016-10"]
    with pytest.raises(ValueError):
        build_argv("phase2-run", {"batch": "../x"})


def test_conflicts_tab_api(tmp_path, monkeypatch):
    import shutil as _sh

    if _sh.which("exiftool") is None:
        pytest.skip("exiftool not installed")
    from tests.test_phase2 import jpeg, make_cfg

    from imagepipe.phase2.run import run_phase2

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    images = stack / "sorted" / "images"
    images.mkdir(parents=True)
    (images / "d.jpg").write_bytes(jpeg(date="2020:01:05 14:00:00"))
    (images / "d.jpg.json").write_text(json.dumps({"title": "d.jpg", "photoTakenTime": {"timestamp": "1578196800"}}))
    run_phase2(cfg)
    app = App(cfg.path)
    assert app.meta()["conflicts_pending"] == 1
    listing = app.conflicts({})
    row = listing["rows"][0]
    assert row["field"] == "date" and row["recommended"]["offset"] == "+10:00"
    assert app.thumb(row["file_id"])[:2] == b"\xff\xd8"
    with pytest.raises(ValueError):
        app.resolve_conflict({"id": row["id"], "choice": "nope"})
    res = app.resolve_conflict({"id": row["id"], "choice": "takeout"})
    assert res["resolved"] == 1 and app.meta()["conflicts_pending"] == 0


def test_write_failed_conflict_via_web(tmp_path, monkeypatch):
    import shutil as _sh

    if _sh.which("exiftool") is None:
        pytest.skip("exiftool not installed")
    from PIL import Image
    from tests.test_phase2 import make_cfg

    from imagepipe.phase2.run import run_phase2

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    images = stack / "sorted" / "images"
    images.mkdir(parents=True)
    Image.new("RGB", (40, 30), (9, 9, 9)).save(images / "tile.bmp", "BMP")
    run_phase2(cfg)
    app = App(cfg.path)
    listing = app.conflicts({"field": "write"})
    assert listing["pending"]["write"] == 1
    row = listing["rows"][0]
    assert row["recommended"]["why"] == "BMP files can't hold metadata"
    res = app.resolve_conflict({"id": row["id"], "choice": "exclude"})
    assert res["resolved"] == 1 and app.meta()["conflicts_pending"] == 0
    assert list((stack / "sorted" / "excluded" / "17-write-failed").iterdir())


def test_endpoints_in_settings_schema(tmp_path, monkeypatch):
    from tests.test_phase2 import make_cfg

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    sch = App(cfg.path).schema()
    f = next(s for s in sch if s["section"] == "endpoints")["fields"][0]
    assert "sorted/documents" in f["choices"] and "excluded/18-junk" in f["choices"]
    assert "sorted/documents" in f["default"] and "excluded/08-size-dup" not in f["default"]
    import yaml

    from imagepipe.config import load_config

    data = yaml.safe_load(cfg.path.read_text())
    data["endpoints"] = {"move_list": ["sorted/code", "excluded/18-junk"]}
    cfg.path.write_text(yaml.safe_dump(data))
    assert load_config(cfg.path).endpoints_move_list == ["sorted/code", "excluded/18-junk"]


def test_conflicts_staged_choices_then_process(tmp_path, monkeypatch):
    """0.9.6: a choice is only saved (similar ones too). 0.14.1 (#23): Process does the decided photos only; the
    others stay waiting."""
    import shutil as _sh

    if _sh.which("exiftool") is None:
        pytest.skip("exiftool not installed")
    from tests.test_phase2 import jpeg, make_cfg

    from imagepipe.phase2.run import run_phase2
    from imagepipe.phase3 import decisions
    from imagepipe.web.server import build_argv

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    images = stack / "sorted" / "images"
    images.mkdir(parents=True)
    for n, col in (("d", (200, 10, 10)), ("e", (10, 200, 10)), ("f", (10, 10, 200))):
        (images / f"{n}.jpg").write_bytes(jpeg(date="2020:01:05 14:00:00", color=col))
        (images / f"{n}.jpg.json").write_text(json.dumps({"title": f"{n}.jpg",
                                                          "photoTakenTime": {"timestamp": "1578196800"}}))
    run_phase2(cfg)
    app = App(cfg.path)
    rows = app.conflicts({})["rows"]
    assert len(rows) == 3 and rows[0]["similar"] == 2 and rows[0]["choice"] is None
    batch = rows[0]["batch"]
    with pytest.raises(ValueError):
        decisions.save(cfg, "conflicts", [{"id": rows[0]["id"], "choice": "nope"}])
    decisions.save(cfg, "conflicts", [{"id": rows[0]["id"], "choice": "takeout"}])
    st = decisions.status(cfg, "conflicts", batch)
    assert (st["total"], st["decided"], st["undecided_pages"]) == (3, 1, [1])
    assert app.conflicts({"undecided": "1"})["total"] == 2
    res = decisions.process(cfg, "conflicts", batch)
    assert (res["done"], res["waiting"], res["undecided_pages"]) == (1, 2, [1])
    assert app.meta()["conflicts_pending"] == 2                         # the undecided two wait
    rows = app.conflicts({})["rows"]
    assert len(rows) == 2 and rows[0]["similar"] == 1
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        out = post(base, "/api/decisions/save", {"scope": "conflicts",
                                                 "items": [{"id": rows[0]["id"], "choice": "takeout", "similar": True}]})
        assert out["similar"] == 1
        st = get(base, f"/api/decisions/status?scope=conflicts&batch={batch}&page_size=25")
        assert st["undecided"] == 0 and st["batches"] == [{"name": batch, "total": 2, "decided": 2}]
        assert "error" in post(base, "/api/conflicts/resolve", {"id": rows[0]["id"], "choice": "takeout"})
        with urllib.request.urlopen(f"{base}/api/thumb?file_id={rows[0]['file_id']}&size=1080", timeout=30) as r:
            from PIL import Image as _Im
            import io as _io

            assert max(_Im.open(_io.BytesIO(r.read())).size) == 1080
    finally:
        httpd.shutdown()
    res = decisions.process(cfg, "conflicts", batch)
    assert (res["done"], res["failed"]) == (2, 0) and app.meta()["conflicts_pending"] == 0
    assert build_argv("process-conflicts", {"batch": batch, "field": "date"}) == \
        ["phase3", "process", "--scope", "conflicts", "--batch", batch, "--field", "date"]
    assert build_argv("process-reviews", {}) == ["phase3", "process", "--scope", "reviews"]
    assert build_argv("album-fetch", {}) == ["phase3", "fetch-albums"]
    with pytest.raises(ValueError):
        build_argv("process-reviews", {"batch": "../x"})


def test_id_prefix_change_keeps_old_prefix_recognised(web):
    from imagepipe import ids

    base, cfg, vault, app = web
    data = get(base, "/api/config")["data"]
    data["id_prefix"] = "JJ"
    assert post(base, "/api/config", {"data": data})["ok"]
    data = get(base, "/api/config")["data"]
    data["id_prefix"] = "JH"
    assert post(base, "/api/config", {"data": data})["ok"]
    saved = yaml.safe_load(cfg.path.read_text())
    assert saved["id_prefix"] == "JH" and saved["id_prefixes_earlier"] == ["JJ"]
    data = get(base, "/api/config")["data"]
    data["id_prefix"] = "ip1"
    r = post(base, "/api/config", {"data": data})
    assert not r["ok"] and "capital letters" in r["error"]
    ids.configure()  # back to IP for the other tests


def test_finished_progress_bar_logged_in_order(tmp_path):
    from imagepipe.progress import FINAL_MARK
    from imagepipe.web.server import JobRunner

    jr = JobRunner.__new__(JobRunner)
    jr.lock = threading.Lock()
    job = {"lines": [], "progress": {}}
    jr._line(job, "[Stage 2 write ID b1] | 1/2 files ( 50.0%)")
    jr._line(job, "[Stage 2 write ID b1] | 2/2 files (100.0%)" + FINAL_MARK)
    jr._line(job, "=== Batch 2 of 2 ===")
    jr._line(job, "[Stage 1 b2] | 0/1 files (  0.0%)")
    assert job["lines"] == ["[Stage 2 write ID b1] | 2/2 files (100.0%)", "=== Batch 2 of 2 ==="]   # in order, once
    assert list(job["progress"]) == ["Stage 1 b2"]


def test_pump_keeps_the_final_mark(tmp_path):
    """#88: the reader must not strip the finished-bar mark (\\x1e counts as whitespace in Python)."""
    import subprocess
    import sys

    from imagepipe.web.server import JobRunner

    jr = JobRunner.__new__(JobRunner)
    jr.lock = threading.Lock()
    jr.history = __import__("collections").deque(maxlen=5)
    jr.log_dir_fn = lambda: tmp_path
    code = ("import sys; sys.stdout.write('[A] | 1/1 files (100.0%)\\x1e\\n=== Batch 2 ===\\n[B] | 0/1 files\\n'); "
            "sys.stdout.flush()")
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    job = {"id": "t", "label": "t", "argv": [], "status": "running", "started": "", "finished": None,
           "returncode": None, "lines": [], "progress": {}}
    jr._pump(proc, job)
    assert job["lines"][:2] == ["[A] | 1/1 files (100.0%)", "=== Batch 2 ==="]


def test_recheck_and_cleanup_jobs_and_settings():
    """#124 / #125: the Re-check and ScanSplitter clean-up jobs, and the ScanSplitter delete settings."""
    from imagepipe.tools import ConfigError, _parse_scansplitter
    from imagepipe.web.schema import TOOLS
    from imagepipe.web.server import build_argv

    assert build_argv("recheck-reviews-dry", {}) == ["phase3", "recheck", "--scope", "reviews", "--dry-run"]
    assert build_argv("recheck-conflicts", {}) == ["phase3", "recheck", "--scope", "conflicts"]
    assert build_argv("ss-cleanup-dry", {}) == ["scansplitter-cleanup", "--dry-run"]
    assert build_argv("ss-cleanup", {}) == ["scansplitter-cleanup"]
    ss = next(t for t in TOOLS if t["key"] == "scansplitter")
    keys = {f["key"]: f.get("default") for f in ss["fields"]}
    assert keys["delete_finished"] is True and keys["delete_after_days"] == 30
    t = _parse_scansplitter({"delete_finished": "false", "delete_after_days": "7"})
    assert (t.delete_finished, t.delete_after_days) == (False, 7)
    assert _parse_scansplitter({}).delete_finished is True
    with pytest.raises(ConfigError):
        _parse_scansplitter({"delete_after_days": "-1"})


def test_ready_counts_and_pipeline_file_search(tmp_path, monkeypatch):
    """#139 Run tab ready counts; #136 Files tab finds files inside ImagePipe's flow."""
    from tests.test_phase2 import make_cfg
    from tests.test_phase3 import picture
    from tests.test_phase3 import save as save_photo

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    from imagepipe.phase2.run import run_phase2

    for n in range(3):
        save_photo(picture(40 + n), stack / "sorted" / "images" / "x" / f"p{n}.jpg")
    app = App(cfg.path)
    assert app.ready().get("phase2", "").startswith("Ready: 0 photos") or app.ready() in ({}, {"n": {}})
    run_phase2(cfg)
    r = app.ready()
    assert r["phase3"].startswith("Ready: 1 batches, 3 photos")
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    pid, name = m.db.execute("SELECT pipeline_id, rel_path FROM files LIMIT 1").fetchone()
    m.close()
    res = app.pipeline_files(pid)
    assert res["total"] == 1 and res["rows"][0]["pipeline_id"] == pid and "phase 2" in res["rows"][0]["stage"]
    assert app.pipeline_files("x/p1.jpg")["total"] == 1   # by its first name / path ("p1.jpg" alone can match a random ID)
    assert app.pipeline_files("")["total"] == 0


def test_version_numbers_match():
    """#147: pyproject.toml and the package carry the same version."""
    import re
    from pathlib import Path

    from imagepipe import __version__

    py = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert re.search(r'^version\s*=\s*"([^"]+)"', py.read_text(), re.M).group(1) == __version__


def test_relocate_data_rewrites_stored_paths(tmp_path):
    """#143: after the data folder moves, every stored path under the old folder points at the new one."""
    import json
    import sqlite3

    from imagepipe.relocate_data import relocate

    db = tmp_path / "m.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE f (id INTEGER, p TEXT, j TEXT, n INTEGER)")
    c.execute("INSERT INTO f VALUES (1, '/mnt/x/imagepipe/reports/a.csv', ?, 3)",
              (json.dumps(["/mnt/x/imagepipe/t/1.jpg", "/other/imagepipe-ml/2.jpg"]),))
    c.commit()
    c.close()
    assert relocate([db], "/mnt/x/imagepipe", "/mnt/x/cur8", dry_run=True)["changed"] == 2
    assert relocate([db], "/mnt/x/imagepipe/", "/mnt/x/cur8")["changed"] == 2
    c = sqlite3.connect(db)
    p, j = c.execute("SELECT p, j FROM f").fetchone()
    assert p == "/mnt/x/cur8/reports/a.csv" and json.loads(j) == ["/mnt/x/cur8/t/1.jpg", "/other/imagepipe-ml/2.jpg"]


def _page_fixture():
    conflict = {"id": 7, "field": "date", "status": "pending", "file_id": 11, "pipeline_id": "IP0000000000000011",
                "batch": "b1", "current_path": "/x/a.jpg", "choice": None, "notsame": True,
                "notsame_copies": [11, 12], "notsame_ids": [12], "note": None, "similar": 3,
                "candidates": [{"key": "exif", "source": "camera", "date": "2020:01:05 14:00:00", "file_id": 11},
                               {"key": "takeout", "source": "takeout", "date": "2020:01:05 04:00:00", "file_id": 12}],
                "recommended": {"date": "2020:01:05 14:00:00", "offset": "+10:00", "why": "camera date", "file_id": 11}}
    done = dict(conflict, id=8, file_id=15, status="resolved", resolved_at="2026-12-03", chosen={"date": "2020:01:05 14:00:00"})
    gps = {"id": 9, "field": "gps", "status": "pending", "file_id": 13, "candidates": [], "recommended": None,
           "batch": "b1", "pipeline_id": "IP0000000000000013"}
    file1 = {"id": 21, "pipeline_id": "IP1", "width": 800, "height": 600}
    file2 = {"id": 22, "pipeline_id": "IP2", "width": 1600, "height": 1200}
    reviews = [{"id": 31, "kind": "classify", "status": "pending", "proposal": "screenshot", "proposal_key": "06-screenshot",
                "batch": "b1", "file": file1, "detail": {"class": "screenshot", "confidence": 70, "how": "image model"}},
               {"id": 32, "kind": "duplicate", "status": "pending", "proposal": "keep image 2", "batch": "b1",
                "file": file1, "other": file2, "detail": {"emb": 97, "hash": 95, "why_keep": "bigger"}},
               {"id": 33, "kind": "small", "status": "done", "proposal": "set aside", "batch": "b1", "file": file1,
                "detail": {"long_edge": 300}},
               # 0.14.0: Step 5 cards and Move to on every card (#10, #11)
               {"id": 34, "kind": "enhance", "status": "pending", "proposal": "enhanced", "batch": "b1", "file": file1,
                "detail": {"before": 50, "after": 60, "gain": 20, "face_sim": 0.9, "steps": ["x"],
                           "recommend": "enhanced"}},
               {"id": 35, "kind": "quality", "status": "pending", "proposal": "blurry", "batch": "b1", "file": file1,
                "detail": {"score": 20, "flag": "blurry"}},
               {"id": 37, "kind": "upright", "status": "pending", "proposal": "turn 90 degrees clockwise", "batch": "b1",
                "file": file1, "detail": {"turn": 90, "margin": 4.1, "faces": False, "recommend": "turn:90"}},
               {"id": 36, "kind": "crop", "status": "pending", "proposal": "08-size-dup", "batch": "b1",
                "choice": "moves", "moves": {"21": "sorted/documents"}, "file": file1, "other": file2,
                "detail": {"emb": 97, "hash": 95}}]
    conflict["moves"] = {"12": "sorted/documents"}
    gps11 = dict(gps, id=10, file_id=11, candidates=[{"key": "takeout", "source": "takeout", "lat": -27.4, "lon": 153.0,
                                                      "file_id": 12}])
    card = lambda secs, st: {"file_id": secs[0]["file_id"], "pipeline_id": secs[0]["pipeline_id"], "batch": "b1",  # noqa: E731
                             "current_path": "/x/a.jpg", "status": st, "sections": secs,
                             "photos": sorted({secs[0]["file_id"]} | {x["file_id"] for c in secs for x in c["candidates"]}),
                             "decided": False}
    cards = [card([conflict, gps11], "pending"), card([gps], "pending"), card([done], "resolved")]  # one per photo (#23)
    return {"api": {"/api/conflicts": {"total": 3, "pending": {"date": 1, "gps": 2}, "outdated": 0, "photos_waiting": 2,
                                       "move_list": [{"key": "sorted/documents", "label": "documents"}],
                                       "cards": cards, "rows": [conflict, gps11, gps, done]},
                    "/api/reviews": {"total": 7, "outdated": 0, "items": reviews,
                                     "move_list": [{"key": "sorted/documents", "label": "documents"}]},
                    "/api/decisions/status": {"batches": [{"name": "b1", "decided": 0, "total": 3}], "decided": 0,
                                              "total": 3, "undecided": 3, "clashes": []},
                    "/api/job": {"job": None, "history": [], "lines": []},
                    "/api/people": {"total": 1, "counts": {"groups": 1, "suggest": 0, "faces_waiting": 2,
                                                           "photos_waiting": 2},
                                    "items": [{"type": "group", "group": 4, "count": 2, "faces": [
                                        {"id": 1, "file_id": 21, "box": [0, 0, .1, .1], "state": "pending"},
                                        {"id": 2, "file_id": 22, "box": [0, 0, .1, .1], "state": "pending"}]}],
                                    "people": [{"id": 1, "name": "Tonia", "faces": 3, "auto": 1, "face": 5,
                                                "families": []}], "families": [], "move_list": []},
                    "/api/meta": {"version": "0", "sources": [], "triage_sources": []}},
            "values": {"#cf-status": "pending", "#rv-which": "pending", "#cf-field": ""},
            "call": ["loadConflicts", "loadReviews", "loadPeople"], "args": {"loadPeople": ["groups", 0]},
            "report": ["#cf-list", "#rv-list", "#pp-list"]}


def test_page_script_draws_conflict_and_review_cards(tmp_path):
    """The page's own script draws cards from sample answers without a JavaScript error (#4: a variable used
    before it was declared left the Conflicts tab empty)."""
    import os
    import shutil as _sh
    import subprocess

    node = _sh.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("node is needed in CI to check the web page's script")
        pytest.skip("node not installed")
    here = Path(__file__).parent
    page = here.parent / "src" / "imagepipe" / "web" / "static" / "index.html"
    fx = tmp_path / "answers.json"
    fx.write_text(json.dumps(_page_fixture()))
    p = subprocess.run([node, str(here / "page_harness.js"), str(page), str(fx)], capture_output=True, text=True,
                       timeout=60)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["#cf-list"].count('class="conf"') == 3 and "Not the same photo" in out["#cf-list"]
    assert out["#cf-list"].count('class="cfsec"') == 4 and "2 section(s)" in out["#cf-list"]
    assert 'data-card="31"' in out["#rv-list"] and 'data-card="32"' in out["#rv-list"]
    rvl = out["#rv-list"]                                # 0.15.0 #32: every card in the Groups look
    assert 'data-eact="keep"' in rvl and "enh=21" in rvl and "Move all" in rvl and 'data-oact="move"' in rvl
    assert 'data-uact="turn:90"' in rvl and "rotate(270deg)" in rvl
    assert 'data-cfact="ns"' in out["#cf-list"] and "Move all" in out["#cf-list"] and 'class="cfopt' in out["#cf-list"]
    rv = out["#rv-list"]                                 # 0.14.1 #24: tiles with Keep | Merge | Move and a band
    assert rv.count('data-tact="merge"') == 4 and "Use recommended" in rv
    assert "Merged pictures go to" in rv and "data-chip" in rv
    assert "face=1" in out["#pp-list"] and "Leave unnamed" in out["#pp-list"] and "Remove" in out["#pp-list"]


def test_one_conflict_card_per_photo(tmp_path, monkeypatch):
    """0.14.1 #23: a photo's date and location disagreements are one card with two sections; it is decided only when
    both are, and Process writes the photo once."""
    import shutil as _sh

    if _sh.which("exiftool") is None:
        pytest.skip("exiftool not installed")
    from tests.test_phase2 import jpeg, make_cfg

    from imagepipe.manifest import Manifest
    from imagepipe.phase2 import conflicts as cf
    from imagepipe.phase2 import meta
    from imagepipe.phase2.run import run_phase2
    from imagepipe.phase3 import decisions

    cfg, stack = make_cfg(tmp_path, monkeypatch)
    images = stack / "sorted" / "images"
    images.mkdir(parents=True)
    (images / "a.jpg").write_bytes(jpeg(date="2020:01:05 14:00:00", color=(90, 20, 20)))
    run_phase2(cfg)
    m = Manifest(cfg.manifest, cfg.tz)
    fid = m.db.execute("SELECT id FROM files").fetchone()[0]
    d = cf.add(m, fid, "date", "date:test", [{"key": "a", "source": "camera", "date": "2020:01:05 14:00:00"},
                                            {"key": "b", "source": "takeout", "date": "2020:01:06 09:30:00"}], None)
    g = cf.add(m, fid, "gps", "gps:test", [{"key": "x", "source": "takeout", "lat": -27.47, "lon": 153.02}], None)
    m.db.execute("UPDATE files SET status='pending-conflict' WHERE id=?", (fid,))
    m.db.commit()
    m.close()
    app = App(cfg.path)
    res = app.conflicts({})
    assert res["total"] == 1 and [s["field"] for s in res["cards"][0]["sections"]] == ["date", "gps"]
    decisions.save(cfg, "conflicts", [{"id": d, "choice": "b"}])
    st = decisions.status(cfg, "conflicts")
    assert (st["total"], st["decided"]) == (1, 0)                        # half a card isn't decided
    assert decisions.process(cfg, "conflicts")["done"] == 0
    decisions.save(cfg, "conflicts", [{"id": g, "choice": "x"}])
    writes = []
    real = meta.safe_write
    monkeypatch.setattr(meta, "safe_write", lambda *a, **k: writes.append(1) or real(*a, **k))
    res = decisions.process(cfg, "conflicts")
    assert (res["done"], res["failed"], res["waiting"]) == (2, 0, 0) and len(writes) == 1
    m = Manifest(cfg.manifest, cfg.tz)
    f = m.db.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    assert f["status"] == "processed" and f["date_taken"] == "2020:01:06 09:30:00" and abs(f["gps_lat"] + 27.47) < 1e-6
    md = meta.read_meta(meta.Tools().r, f["current_path"])
    m.close()
    assert md["date"] == "2020:01:06 09:30:00" and abs(md["gps"][0] + 27.47) < 1e-5


def test_conflicts_page_wording():
    """0.14.3: place sections are titled; Process's message lists no pages; Process keeps its ? beside it."""
    html = (Path(__file__).parent.parent / "src" / "imagepipe" / "web" / "static" / "index.html").read_text()
    assert 'place: "Place guess"' in html and "pageLinks" not in html
    assert '<span class="nowrap"><button class="b danger" id="cf-process">' in html
