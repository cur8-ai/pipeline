"""Step 5 (0.14.0, #11): enhance, describe, faces - batch by batch after Step 4 Enrich.

    cur8 step5 run [--batch B | --count N | --all]
    cur8 step5 enhance-test [--count 200]      (writes nothing; report on the Logs tab)
    cur8 step5 aeye-scan [--count 500]         (read-only: which descriptions/keywords look like A-Eye's)

Per batch, one sub-step at a time over the whole batch (one GPU job at a time across Cur8; each GPU sub-step takes
the GPU turn, loads its model, runs the batch, unloads):

1. partial-corruption check (no GPU): more than corrupt_pct damaged -> excluded/10-corrupt, no card
2. enhance + score (cur8-enhance): clear wins kept, clear losses dropped, close calls to the viewer (Review tab,
   Enhancement); with Manual check ticked every one goes to the viewer
3. AI description and tags (Ollama), with the final document check (-> quarantine/document-possible, no card)
   and the accidental question; then blurry / accidental -> keyword + Review card
4. faces (cur8-enhance): auto-tagged at face_auto, otherwise the People tab; a photo waits until every face has a
   state
5. final write, once nothing waits: caption (yours | AI: ... | People: ...), tags, quality keyword, face areas,
   People/ and Families/ tags

A photo waiting for you holds only itself: the rest of the batch carries on, and the next run finishes it.
"""

from __future__ import annotations

import csv
import io
import json
import random
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from imagepipe.phase2 import meta
from imagepipe.phase2.run import Phase2
from imagepipe.phase3.features import MLDown
from imagepipe.progress import Progress
from imagepipe.step5 import client as cl
from imagepipe.step5 import faces as fc
from imagepipe.step5 import ops
from imagepipe.step5.config import Step5Config
from imagepipe.step5.corrupt import damaged_share
from imagepipe.step5.gpu import gpu_turn


def say(msg: str) -> None:
    print(msg, flush=True)


class Step5(Phase2):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.s5: Step5Config = cfg.step5 or Step5Config()
        ops.schema(self.m.db)
        from imagepipe.phase3.run import p3_schema

        p3_schema(self.m.db)
        self.m.db.commit()
        from imagepipe.phase3.albums import ollama_of

        self.ollama = ollama_of(cfg)
        t = cfg.tools
        self.enh = cl.Enhance(t.enhance.url) if t and t.enhance and t.enhance.url else None
        self.counts: Counter = Counter()

    def bump(self, k: str, n: int = 1) -> None:
        self.counts[k] += n

    # -- batches ------------------------------------------------------------------------------------
    def todo(self, batch: str | None, count: int | None) -> list[str]:
        if batch:
            return [batch]
        tables = {r[0] for r in self.m.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "p4_batches" not in tables:
            return []
        names = [r[0] for r in self.m.db.execute(
            "SELECT name FROM p4_batches WHERE status='done' AND name NOT IN (SELECT name FROM p5_batches WHERE "
            "status='done') ORDER BY name")]
        return names if count is None else names[:count]

    def photos(self, batch: str) -> list:
        return self.m.db.execute(
            "SELECT * FROM files WHERE batch=? AND status IN ('processed', 'pending-conflict') AND current_path IS NOT "
            "NULL ORDER BY id", (batch,)).fetchall()

    def p5(self, fid: int):
        return ops.p5row(self.m.db, fid)

    def waiting_card(self, fid: int, kinds=("enhance", "quality")) -> bool:
        return bool(self.m.db.execute(
            f"SELECT 1 FROM reviews WHERE file_id=? AND status='pending' AND kind IN ({','.join('?' * len(kinds))})",
            (fid, *kinds)).fetchone())

    def card(self, kind: str, f, proposal: str, detail: dict) -> None:
        if self.waiting_card(f["id"], (kind,)):
            return
        self.m.db.execute("INSERT INTO reviews (kind, file_id, proposal, detail, auto, dry, status, batch, created_at) "
                          "VALUES (?, ?, ?, ?, 0, 0, 'pending', ?, ?)",
                          (kind, f["id"], proposal, json.dumps(detail), f["batch"], self.m.now()))
        self.bump(f"card:{kind}")

    # -- services -----------------------------------------------------------------------------------
    def enhance_ready(self) -> bool:
        if self.enh is None:
            say("cur8-enhance isn't set up (Settings > External tools > cur8-enhance) - no enhancement or faces.")
            return False
        cl.wait_for(self.enh.health, "cur8-enhance", self.s5.service_wait_minutes, say)
        self.gpu_room()
        return True

    def gpu_room(self) -> None:
        """Wait (with a line every minute) until the GPU has min_free_gpu_mb free - something outside Cur8 may hold
        it - up to service_wait_minutes."""
        start = time.monotonic()
        while True:
            g = (self.enh.health() or {}).get("gpu")
            if not g or g.get("free_mb", 0) >= self.s5.min_free_gpu_mb:
                return
            if time.monotonic() - start > self.s5.service_wait_minutes * 60:
                raise cl.ServiceDown(f"the GPU stayed full ({g.get('free_mb')} MB free, {self.s5.min_free_gpu_mb} MB "
                                     "needed)")
            say(f"[waiting for GPU] {g.get('free_mb'):,} MB free, {self.s5.min_free_gpu_mb:,} MB needed - checking "
                "again in a minute")
            time.sleep(60)

    # -- 0. moves chosen on the People tab --------------------------------------------------------------
    def people_moves(self) -> None:
        from imagepipe.moving import close_waiting, move_photo

        rows = self.m.db.execute("SELECT * FROM p5_moves").fetchall()
        for mv in rows:
            f = self.row(mv["file_id"])
            if f is not None and f["status"] not in ("excluded", "moved-out"):
                try:
                    msg = move_photo(self, f, mv["dest"], "moved on the People tab")
                    close_waiting(self, f["id"], "the photo was moved on the People tab")
                    say(f"{f['pipeline_id']}: {msg}")
                    self.bump("moved (People tab)")
                except (OSError, ValueError) as exc:
                    say(f"{f['pipeline_id']}: not moved - {exc}")
                    continue
            self.m.db.execute("DELETE FROM p5_moves WHERE file_id=?", (mv["file_id"],))
            self.m.db.commit()

    # -- 1. partial corruption -------------------------------------------------------------------------
    def corrupt_check(self, rows: list, prog) -> list:
        left = []
        for f in rows:
            prog.update(extra=f"damage check: {Path(f['current_path']).name}")
            r = self.p5(f["id"])
            if r is not None and r["corrupt"] is not None:
                left.append(f)
                continue
            share, why = damaged_share(f["current_path"])
            ops.p5set(self.m.db, f["id"], batch=f["batch"], corrupt=share, corrupt_why=why)
            if share > self.s5.corrupt_pct:
                self.exclude(f, "10-corrupt", f"quality/corrupt-partial: {share:.0f} % damaged ({why})")
                self.bump("corrupt (moved to 10-corrupt)")
            else:
                left.append(f)
            self.m.db.commit()
        return left

    # -- 2. enhance -----------------------------------------------------------------------------------------
    def face_sim(self, a: bytes, b: bytes) -> float | None:
        """Lowest ArcFace similarity between each face in the original and the same face in the enhanced picture;
        a face that can't be found again counts 0. None: no faces."""
        import numpy as np

        fa, fb = self.enh.faces(a), self.enh.faces(b)
        fa = [x for x in fa if x.get("emb")]
        if not fa:
            return None
        low = 1.0
        for x in fa:
            cands = [(fc.iou(x["box"], y["box"]), y) for y in fb if y.get("emb")]
            best = max(cands, key=lambda c: c[0]) if cands else (0, None)  # a tie never compares the faces
            if best[1] is None or best[0] < 0.3:
                return 0.0
            va, vb = np.asarray(x["emb"], np.float32), np.asarray(best[1]["emb"], np.float32)
            low = min(low, float(va @ vb / max(np.linalg.norm(va) * np.linalg.norm(vb), 1e-9)))
        return round(low, 4)

    def judge(self, before: float, after: float, sim: float | None, restored: bool) -> tuple[str, str]:
        """(decision: enhanced | original | review, recommendation for the viewer)."""
        s = self.s5
        gain = (after - before) / max(before, 1.0) * 100.0
        changed = sim is not None and sim < s.face_changed
        same = sim is None or sim >= s.face_same
        rec = "enhanced" if gain > 0 and not changed else "original"
        if s.manual_check:
            return "review", rec
        if changed or gain <= 0:
            return "original", rec
        if not restored:  # already good, auto-levels only: kept only if it scores higher
            return ("enhanced" if same else "review"), rec
        if gain >= s.keep_gain_pct and same:
            return "enhanced", rec
        return "review", rec

    def enhance_one(self, f, out: dict | None = None) -> str:
        path = Path(f["current_path"])
        ext = path.suffix.lstrip(".").lower()
        if ext not in ops.ENHANCE_EXT:
            ops.p5set(self.m.db, f["id"], enh_decision="skipped", enh_at=self.m.now(),
                      note=f"{ext} pictures aren't enhanced (JPEG and PNG only)")
            return "skipped"
        data = path.read_bytes()
        before = self.enh.score([data])[0]
        restore = before < self.s5.skip_restore_score
        long_edge = max(int(f["width"] or 0), int(f["height"] or 0))
        upscale = 0 < long_edge < self.s5.upscale_below_px
        enhanced, steps = self.enh.enhance(data, restore, upscale, "png" if ext == "png" else "jpeg")
        after = self.enh.score([enhanced])[0]
        sim = self.face_sim(data, enhanced)
        decision, rec = self.judge(before, after, sim, restore)
        detail = {"before": before, "after": after, "gain": round((after - before) / max(before, 1) * 100, 1),
                  "face_sim": sim, "steps": steps, "recommend": rec, "restored": restore, "upscaled": upscale}
        if out is not None:  # the Enhance test: nothing kept in the flow
            out.update(detail, decision=decision, image=enhanced)
            return decision
        d = ops.enhance_dir(self, f["batch"])
        d.mkdir(parents=True, exist_ok=True)
        copy = d / f"{f['pipeline_id']}{path.suffix}"
        copy.write_bytes(enhanced)
        ops.p5set(self.m.db, f["id"], q_before=before, q_after=after, face_sim=sim, enhanced_path=str(copy),
                  enh_steps=", ".join(steps), enh_decision=decision, enh_at=self.m.now())
        if decision == "review":
            self.card("enhance", f, rec, detail)
        else:
            ops.keep_choice(self, f, decision)
        self.bump(f"enhance:{decision}")
        return decision

    # -- 3. describe -------------------------------------------------------------------------------------------
    def describe_one(self, f) -> None:
        from imagepipe.phase3 import features as ft

        im = ft.load(f["current_path"], 1024)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        ans = cl.describe_retry(self.ollama, buf.getvalue(), self.s5.max_keywords)  # one retry, then an error (#17 #21)
        ops.p5set(self.m.db, f["id"], desc=ans["description"] or None, ai_new=json.dumps(ans["tags"]),
                  doc=int(ans["document"]), accidental=int(ans["accidental"]), described_at=self.m.now())
        self.bump("described")

    def document_check(self, f) -> bool:
        """The final document check: the vision model says document and the words read agree (Step 3's rule)."""
        r = self.p5(f["id"])
        if not r or not r["doc"]:
            return False
        p3 = self.m.db.execute("SELECT ocr_words FROM p3_files WHERE file_id=?", (f["id"],)).fetchone()
        words = p3[0] if p3 and p3[0] is not None else None
        need = (self.cfg.phase3.ocr_words if self.cfg.phase3 else 20)
        if words is not None and words < need:
            return False
        from imagepipe.moving import close_waiting, move_photo

        ok, msg = meta.safe_write(self.tools, Path(f["current_path"]), {"XMP-dc:Subject-": ["document/possible"],
                                                                        "XMP-dc:Subject+": ["document/possible"]},
                                  ident=f["pipeline_id"] if not meta.is_raw(f["current_path"]) else None)
        move_photo(self, f, "quarantine/document-possible", "the final document check (Step 5)" +
                   ("" if ok else f" - keyword not written: {msg[:80]}"))
        close_waiting(self, f["id"], "moved to quarantine/document-possible by Step 5")
        self.bump("document (moved to quarantine/document-possible)")
        return True

    def quality_check(self, f) -> None:
        r = self.p5(f["id"])
        if r is None or r["quality_flag"] or r["enh_decision"] == "review":
            return
        score = r["q_after"] if r["enh_decision"] in ("enhanced", "both") else r["q_before"]
        flag = None
        if score is not None and r["accidental"] and score < self.s5.accidental_score:
            flag = "accidental"
        elif score is not None and score < self.s5.blurry_score:
            flag = "blurry"
        if flag:
            ops.p5set(self.m.db, f["id"], quality_flag=flag)
            self.card("quality", f, flag, {"score": score, "flag": flag, "description": r["desc"]})

    # -- 4. faces -------------------------------------------------------------------------------------------------
    def faces_one(self, f) -> int:
        path = Path(f["current_path"])
        found = self.enh.faces(path.read_bytes())
        md = meta.read_meta(self.tools.r, path)
        new = fc.add_photo(self.m.db, f["id"], found, md.get("regions"), md.get("orientation") or 1)
        ops.p5set(self.m.db, f["id"], faces_at=self.m.now())
        self.bump("faces found", len(new))
        return len(new)

    # -- 5. final write -------------------------------------------------------------------------------------------
    def ready(self, f) -> tuple[bool, str]:
        r = self.p5(f["id"])
        if r is None:
            return False, "not started"
        if self.waiting_card(f["id"], ("enhance", "quality", "upright")):
            return False, "waiting for its Review card"
        if self.s5.enhance and self.enh is not None and not r["enh_decision"]:
            return False, "not enhanced yet"
        if self.s5.describe and self.ollama and not r["described_at"]:
            return False, "not described yet"
        if self.s5.faces and self.enh is not None:
            if not r["faces_at"]:
                return False, "faces not looked at yet"
            done, _rows = fc.photo_faces(self.m.db, f["id"])
            if not done:
                return False, "waiting for names on the People tab"
        return True, ""

    # -- before anything: the services this run needs (#15) -----------------------------------------------------
    def preflight(self, need_enhance: bool = True) -> str | None:
        """Why this run can't start, or None. Enhancement or faces on -> cur8-enhance must be set up and answer;
        AI description on -> Ollama must be set up and answer. Nothing is done when one is missing."""
        s = self.s5
        if need_enhance and (s.enhance or s.faces):
            if self.enh is None:
                return ("cur8-enhance isn't set up, and Settings > Step 5 has enhancement or faces switched on. Set "
                        "its address in Settings > External tools > cur8-enhance (e.g. http://127.0.0.1:8040), or "
                        "switch enhancement and faces off.")
            try:
                self.enh.health()
            except cl.ServiceDown as exc:
                return f"cur8-enhance isn't answering ({exc}). Check the cur8-enhance container is running."
        if s.describe:
            if not self.ollama:
                return ("Ollama isn't set up, and Settings > Step 5 has AI description switched on. Set it in "
                        "Settings > External tools > Ollama, or switch AI description off.")
            try:
                cl.ollama_health(self.ollama)
            except cl.ServiceDown as exc:
                return f"Ollama isn't answering ({exc}). Check the Ollama container is running."
        return None

    # -- the run ------------------------------------------------------------------------------------------------
    def run(self, batch: str | None = None, count: int | None = 1, batches: list[str] | None = None) -> dict:
        why = self.preflight()
        if why:
            say(f"Step 5 can't start: {why}")
            return {"status": "stopped", "batches": [], "stats": {}, "why": why}
        names = batches if batches is not None else self.todo(batch, count)
        self.people_moves()
        if not names:
            say("No batches waiting for Step 5 (Step 4 has to finish a batch first).")
            return {"status": "finished", "batches": [], "stats": {}}
        work = {b: self.photos(b) for b in names}
        total = sum(len(v) for v in work.values())
        say(f"Step 5: {len(names):,} batch(es), {total:,} photos ({names[0]} to {names[-1]})")
        from imagepipe.jobeta import JobETA

        eta = JobETA(self.m, "step5", "Step 5", [(b, len(work[b])) for b in names])  # the Whole job line (#22)
        self.run_id = self.m.start_run("step5", names[0])
        out_dir = self.cfg.reports_dir / "step5"
        out_dir.mkdir(parents=True, exist_ok=True)
        report = out_dir / f"step5-{datetime.now(self.cfg.tz):%Y%m%d-%H%M%S}.csv"
        rows_out: list = []
        status, done = "finished", []

        def rec(f, part, result):
            rows_out.append([f["batch"], f["pipeline_id"], f["current_path"], part, result])

        def each(label, rows, fn):
            with Progress(label, total=len(rows), unit="photos") as prog:
                for f in rows:
                    prog.update(extra=Path(f["current_path"]).name)
                    f = self.row(f["id"])
                    if f is None or f["status"] not in ("processed", "pending-conflict"):
                        continue
                    try:
                        rec(f, label, fn(f) or "done")
                    except cl.ServiceDown:
                        raise
                    except MLDown as exc:  # the service went away mid-run: a whole-run problem
                        raise cl.ServiceDown(str(exc)) from exc
                    except Exception as exc:  # noqa: BLE001 - one bad photo never stops the run (#21)
                        self.m.db.rollback()
                        ops.p5set(self.m.db, f["id"], note=f"{label}: {type(exc).__name__}: {exc}"[:300])
                        self.bump("errors")
                        rec(f, label, f"error: {exc}"[:200])
                    self.m.db.commit()

        try:
            for b in names:
                say(f"-- batch {b}")
                with Progress(f"{b} damage check", total=len(work[b]), unit="photos") as prog:
                    left = self.corrupt_check(work[b], prog)
                if self.s5.enhance and self.enh is not None:
                    todo = [f for f in left if not (self.p5(f["id"]) or {"enh_decision": None})["enh_decision"]]
                    if todo:
                        with gpu_turn(self.cfg, f"Step 5 enhance {b}"):
                            if self.enhance_ready():
                                try:
                                    each(f"{b} enhance", todo, self.enhance_one)
                                finally:
                                    self.enh.unload()
                elif not self.s5.enhance:
                    for f in left:
                        if not (self.p5(f["id"]) or {"enh_decision": None})["enh_decision"]:
                            ops.p5set(self.m.db, f["id"], enh_decision="off")
                    self.m.db.commit()
                if self.s5.describe and self.ollama:
                    todo = [f for f in self.photos(b) if not (self.p5(f["id"]) or {"described_at": 1})["described_at"]]
                    if todo:
                        with gpu_turn(self.cfg, f"Step 5 describe {b}"):
                            try:
                                each(f"{b} describe", todo, self.describe_one)
                            finally:
                                cl.ollama_unload(self.ollama)
                    for f in self.photos(b):
                        if not self.document_check(f):
                            self.quality_check(f)
                        self.m.db.commit()
                else:
                    for f in self.photos(b):
                        self.quality_check(f)
                    self.m.db.commit()
                if self.s5.faces and self.enh is not None:
                    todo = [f for f in self.photos(b) if not (self.p5(f["id"]) or {"faces_at": 1})["faces_at"]]
                    if todo:
                        with gpu_turn(self.cfg, f"Step 5 faces {b}"):
                            if self.enhance_ready():
                                try:
                                    each(f"{b} faces", todo, self.faces_one)
                                finally:
                                    self.enh.unload()
                    m = fc.match(self.m.db, self.s5)
                    self.m.db.commit()
                    if m:
                        say(f"Faces: {m.get('auto', 0):,} auto-tagged, {m.get('suggested', 0):,} 'Is this ...?', "
                            f"{m.get('unknown', 0):,} unknown (People tab)")
                waiting = 0
                finals = [f for f in self.photos(b) if not (self.p5(f["id"]) or {"final_at": 1})["final_at"]]
                with Progress(f"{b} final write", total=len(finals), unit="photos") as prog:
                    for f in finals:
                        prog.update(extra=Path(f["current_path"]).name)
                        ok, why = self.ready(f)
                        if not ok:
                            waiting += 1
                            rec(f, "final", f"waiting: {why}")
                            continue
                        try:
                            rec(f, "final", ops.final_write(self, f, self.s5, self.s5.faces and self.enh is not None))
                            self.bump("finished")
                        except Exception as exc:  # noqa: BLE001 - one bad photo never stops the run
                            self.m.db.rollback()
                            ops.p5set(self.m.db, f["id"], note=str(exc)[:300])
                            self.bump("errors")
                            rec(f, "final", f"error: {exc}"[:200])
                        self.m.db.commit()
                st = "waiting" if waiting else "done"
                self.m.db.execute("INSERT INTO p5_batches (name, status, done_at) VALUES (?, ?, ?) ON CONFLICT(name) "
                                  "DO UPDATE SET status=excluded.status, done_at=excluded.done_at",
                                  (b, st, self.m.now() if st == "done" else None))
                self.m.db.commit()
                if waiting:
                    say(f"{b}: {waiting:,} photo(s) waiting for you (Review tab / People tab); the next run finishes them")
                done.append(b)
                eta.batch_done(len(work[b]), b)
        except cl.ServiceDown as exc:
            status = "stopped"
            say(f"Stopped: {exc}. Everything done so far is kept; run Step 5 again when it is back.")
        except KeyboardInterrupt:
            status = "interrupted"
            say("Stopped. Photos done so far stay done; the next run carries on.")
        finally:
            eta.close()
            with open(report, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["batch", "pipeline_id", "file", "part", "result"])
                w.writerows(rows_out)
            say(f"Report: {report}")
            self.m.finish_run(self.run_id, status, dict(self.counts))
        say("Step 5: " + (", ".join(f"{v:,} {k}" for k, v in sorted(self.counts.items())) or "nothing to do"))
        return {"status": status, "batches": done, "stats": dict(self.counts), "report": str(report)}


def run_step5(cfg, batch: str | None = None, count: int | None = 1) -> dict:
    p = Step5(cfg)
    try:
        return p.run(batch, count)
    finally:
        p.close()


# -- Redo Step 5 (Tools tab, #16) ---------------------------------------------------------------------------------
def batch_summary(cfg) -> list[dict]:
    """Every batch Step 5 has finished (or left waiting) that still has photos: how many photos, and how many were
    enhanced, described, looked at for faces and written. missing = enhancement or faces not done for some."""
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        ops.schema(m.db)
        s5 = cfg.step5 or Step5Config()
        rows = m.db.execute(
            "SELECT b.name, b.status, COUNT(f.id), "
            "SUM(q.enh_decision IS NOT NULL AND q.enh_decision != 'off'), SUM(q.described_at IS NOT NULL), "
            "SUM(q.faces_at IS NOT NULL), SUM(q.final_at IS NOT NULL), SUM(q.note IS NOT NULL AND q.final_at IS NULL) "
            "FROM p5_batches b JOIN files f ON f.batch = b.name AND f.status IN ('processed', 'pending-conflict') "
            "LEFT JOIN p5_files q ON q.file_id = f.id GROUP BY b.name ORDER BY b.name").fetchall()
        out = []
        for name, st, n, enh, desc, faces, final, failed in rows:
            enh, desc, faces, final, failed = (int(x or 0) for x in (enh, desc, faces, final, failed))
            missing = (s5.enhance and enh < n) or (s5.faces and faces < n)
            out.append({"name": name, "status": st, "photos": n, "enhanced": enh, "described": desc, "faces": faces,
                        "written": final, "failed": failed, "missing": bool(missing)})
        return out
    finally:
        m.close()


def run_redo(cfg, names: list[str]) -> dict:
    """Step 5 again for these finished batches: each photo gets the parts it missed. A photo already enhanced isn't
    enhanced again, names already given are kept, and every photo gets its final write again."""
    p = Step5(cfg)
    try:
        why = p.preflight()
        if why:
            say(f"Step 5 can't start: {why}")
            return {"status": "stopped", "batches": [], "stats": {}}
        known = {r[0] for r in p.m.db.execute("SELECT name FROM p5_batches")}
        names = [n for n in dict.fromkeys(names) if n in known]
        if not names:
            say("None of those batches has been through Step 5.")
            return {"status": "finished", "batches": [], "stats": {}}
        for b in names:
            p.m.db.execute("UPDATE p5_files SET enh_decision=NULL WHERE batch=? AND enh_decision='off'", (b,))
            p.m.db.execute("UPDATE p5_files SET described_at=NULL WHERE batch=? AND COALESCE(TRIM(desc), '')=''",
                           (b,))  # an empty answer was saved as described before 0.14.1 (#17)
            p.m.db.execute("UPDATE p5_files SET final_at=NULL, note=NULL WHERE batch=?", (b,))
            p.m.db.execute("UPDATE p5_batches SET status='waiting', done_at=NULL WHERE name=?", (b,))
        p.m.db.commit()
        say(f"Redo Step 5: {len(names):,} batch(es) - {', '.join(names[:12])}{' ...' if len(names) > 12 else ''}")
        return p.run(batches=names)
    finally:
        p.close()


# -- the Enhance test (Tools tab) -------------------------------------------------------------------------------
def run_enhance_test(cfg, count: int | None = None) -> dict:
    """About `count` random photos through enhance + score + face check with the current settings. Nothing in the
    flow changes: the report counts would-be kept / discarded / viewer, with before/after samples to look at."""
    p = Step5(cfg)
    try:
        count = count or p.s5.test_count
        if p.enh is None:
            say("cur8-enhance isn't set up (Settings > External tools > cur8-enhance).")
            return {"status": "stopped", "results": {}}
        try:
            p.enh.health()
        except cl.ServiceDown as exc:
            say(f"cur8-enhance isn't answering ({exc}).")
            return {"status": "stopped", "results": {}}
        rows = [r for r in p.m.db.execute("SELECT * FROM files WHERE status IN ('processed', 'pending-conflict') AND "
                                          "current_path IS NOT NULL").fetchall()
                if Path(r["current_path"]).suffix.lstrip(".").lower() in ops.ENHANCE_EXT]
        random.Random(11).shuffle(rows)
        rows = [r for r in rows if Path(r["current_path"]).is_file()][:count]
        stamp = f"{datetime.now(cfg.tz):%Y%m%d-%H%M%S}"
        out_dir = cfg.reports_dir / "step5" / f"enhance-test-{stamp}"
        out_dir.mkdir(parents=True, exist_ok=True)
        table, lines = Counter(), []
        say(f"Enhance test: {len(rows):,} photos - nothing in the flow changes")
        with gpu_turn(cfg, "Step 5 Enhance test"):
            p.enhance_ready()
            try:
                with Progress("Enhance test", total=len(rows), unit="photos") as prog:
                    for f in rows:
                        prog.update(extra=Path(f["current_path"]).name)
                        res: dict = {}
                        try:
                            dec = p.enhance_one(f, out=res)
                        except cl.ServiceDown:
                            raise
                        except (OSError, ValueError) as exc:
                            lines.append([f["pipeline_id"], "", "", "", "", f"error: {exc}"[:200], ""])
                            continue
                        table[dec] += 1
                        sample = ""
                        if len([x for x in lines if x[6]]) < 60:  # before/after samples to look at
                            from PIL import Image

                            sample = f"{f['pipeline_id']}"
                            with Image.open(io.BytesIO(res["image"])) as im:
                                im.thumbnail((1600, 1600))
                                im.convert("RGB").save(out_dir / f"{sample}-enhanced.jpg", quality=88)
                            from imagepipe.phase3 import features as ft

                            ft.load(f["current_path"], 1600).save(out_dir / f"{sample}-original.jpg", quality=88)
                        lines.append([f["pipeline_id"], res["before"], res["after"], res["gain"], res["face_sim"],
                                      dec, sample])
            finally:
                p.enh.unload()
        with open(out_dir / "enhance-test.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["pipeline_id", "score before", "score after", "gain %", "face similarity", "would be",
                        "sample"])
            w.writerows(lines)
        n = sum(table.values()) or 1
        words = {"enhanced": "kept automatically", "original": "discarded automatically", "review": "to the viewer"}
        md = ["# Enhance test", "", f"{sum(table.values()):,} photos, settings as they are now.", "",
              "| would be | photos | share |", "|---|---|---|"]
        md += [f"| {words.get(k, k)} | {v:,} | {100 * v / n:.0f} % |" for k, v in table.most_common()]
        md += ["", "Before/after samples: the -original.jpg and -enhanced.jpg files in this folder."]
        (out_dir / "enhance-test.md").write_text("\n".join(md) + "\n", encoding="utf-8")
        say("\n".join(md))
        say(f"Report: {out_dir / 'enhance-test.md'}")
        return {"status": "finished", "results": dict(table), "report": str(out_dir / "enhance-test.md")}
    finally:
        p.close()


# -- the A-Eye scan (Tools tab) ---------------------------------------------------------------------------------
def _pattern(text: str) -> str:
    """A rough shape of a description: its first three words, numbers as #."""
    words = re.sub(r"\d+", "#", text).split()
    return " ".join(words[:3]) + (" ..." if len(words) > 3 else "")


def run_aeye_scan(cfg, count: int = 500) -> dict:
    """Read-only: the descriptions and keywords already in a sample of photos, grouped by pattern with examples, so
    you can tell Cur8 which are A-Eye's (Settings > Step 5 > A-Eye descriptions / keywords)."""
    p = Phase2(cfg)
    try:
        rows = [r for r in p.m.db.execute("SELECT id, pipeline_id, current_path FROM files WHERE status IN "
                                          "('processed', 'pending-conflict') AND current_path IS NOT NULL")]
        random.Random(5).shuffle(rows)
        rows = rows[:count]
        pats: dict[str, list] = {}
        kw_with: Counter = Counter()
        kw_all: Counter = Counter()
        with Progress("A-Eye scan (read-only)", total=len(rows), unit="photos") as prog:
            for r in rows:
                prog.update(extra=Path(r["current_path"]).name)
                if not Path(r["current_path"]).is_file():
                    continue
                md = meta.read_meta(p.tools.r, r["current_path"])
                cap = (md.get("captions") or [""])[0]
                kws = md.get("keywords") or []
                kw_all.update(kws)
                if cap:
                    pats.setdefault(_pattern(cap), []).append((r["pipeline_id"], cap))
                    kw_with.update(kws)
        out_dir = cfg.reports_dir / "step5"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"aeye-scan-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}.md"
        md = ["# A-Eye scan (read-only)", "", f"{len(rows):,} photos looked at; "
              f"{sum(len(v) for v in pats.values()):,} have a description.", "",
              "## Descriptions by pattern (most common first)", ""]
        for pat, items in sorted(pats.items(), key=lambda kv: -len(kv[1]))[:40]:
            md.append(f"### `{pat}` - {len(items):,} photo(s)")
            md += [f"- {pid}: {text[:200]}" for pid, text in items[:5]] + [""]
        md += ["## Keywords on photos with a description (top 60)", "", "| keyword | photos | of all photos |",
               "|---|---|---|"]
        md += [f"| {k} | {v:,} | {kw_all[k]:,} |" for k, v in kw_with.most_common(60)]
        md += ["", "Tell Cur8 which are A-Eye's: Settings > Step 5 > A-Eye descriptions (regular expressions) and "
                   "A-Eye keywords (wildcards)."]
        path.write_text("\n".join(md) + "\n", encoding="utf-8")
        say(f"Report: {path}")
        return {"status": "finished", "report": str(path), "patterns": len(pats)}
    finally:
        p.close()


# -- the People tab (web UI) -------------------------------------------------------------------------------------
def people_listing(cfg, view: str, offset: int = 0, limit: int = 25, person_id: int | None = None) -> dict:
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        ops.schema(m.db)
        return fc.listing(m.db, view, offset, limit, person_id)
    finally:
        m.close()


def people_act(cfg, body: dict) -> dict:
    from imagepipe import moving
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        ops.schema(m.db)
        return fc.act(m.db, cfg.step5 or Step5Config(), body, lambda k: moving.valid(cfg, k))
    finally:
        m.close()


def status_text(cfg) -> str:
    from imagepipe.manifest import Manifest

    m = Manifest(cfg.manifest, cfg.tz)
    try:
        ops.schema(m.db)
        done = m.db.execute("SELECT COUNT(*) FROM p5_batches WHERE status='done'").fetchone()[0]
        waiting = m.db.execute("SELECT COUNT(*) FROM p5_batches WHERE status='waiting'").fetchone()[0]
        faces = m.db.execute("SELECT COUNT(*) FROM p5_faces WHERE state='pending'").fetchone()[0]
        return f"Step 5: {done:,} batch(es) done, {waiting:,} with photos waiting; {faces:,} face(s) on the People tab"
    finally:
        m.close()
