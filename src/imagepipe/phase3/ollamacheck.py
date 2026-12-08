"""Re-check waiting Review cards with Ollama (0.13.0) - Tools tab, `cur8 phase3 ollama-recheck`.

Every waiting Review card without a choice (one type, or all) is shown to Ollama from scratch. Ollama's answer can
change Cur8's *recommendation* on the card (what "recommended choice" on the Review cards bar applies); it never
makes a choice and never moves anything. Duplicates and crops are sent as one picture with both side by side;
groups as one numbered grid. Every answer is written to the `ollama_checks` table and a CSV report (Logs tab):
card, type, the recommendation before, Ollama's answer and reason, the recommendation after, and whether it
changed - material for building a better model later. A stopped run carries on where it left off next time.
"""

from __future__ import annotations

import csv
import json
import time
from datetime import datetime

from PIL import Image, ImageDraw

from imagepipe.manifest import Manifest
from imagepipe.phase3 import features as ft
from imagepipe.progress import Progress

SCHEMA = """
CREATE TABLE IF NOT EXISTS ollama_check_runs (
    id          INTEGER PRIMARY KEY,
    rtype       TEXT,          -- the Review type checked ('' = all)
    model       TEXT,
    started_at  TEXT,
    finished_at TEXT           -- NULL: stopped part-way - the next run of the same type carries on
);
CREATE TABLE IF NOT EXISTS ollama_checks (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER,
    card_id    INTEGER,
    rtype      TEXT,
    file_id    INTEGER,
    other_id   INTEGER,
    before     TEXT,           -- Cur8's recommendation before
    answer     TEXT,           -- Ollama's answer (JSON)
    why        TEXT,
    after      TEXT,           -- the recommendation after
    changed    INTEGER,
    checked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ollama_checks_run ON ollama_checks (run_id, card_id);
"""

CLASSIFY_DEST = {"screenshot": "06-screenshot", "meme": "07-meme-graphic", "document": "documents"}
SKIPPED = {"small": "Ollama can't judge whether a small photo is worth keeping",
           "pdf": "PDF cards aren't re-checked", "other": "no Ollama question for this card"}
GRID_MAX = 9
CONF = ("high", "medium")   # answers this sure change a recommendation; "low" never does

PAIR_PROMPT = (
    "These are two pictures side by side: picture 1 on the left, picture 2 on the right. Answer with JSON only: "
    '{"same": one of "same photo", "crop", "different", "confidence": one of "high", "medium", '
    '"low", "why": a few words}. "same photo" = the same shot, perhaps resized, recompressed, rotated, edited or '
    'with different colours. "crop" = one shows only part of the other. "different" = different moments, poses or '
    'scenes, even if they look alike.')
GRID_PROMPT = (
    "These are {n} pictures in a grid, numbered 1 to {n} in their top-left corners. Some may be copies of the same "
    "photo (perhaps resized, cropped, rotated, edited or recoloured); others may be different moments or scenes. "
    "Answer with JSON only: {{\"groups\": [[numbers that are the same photo], ...] - every number in exactly one "
    "group, \"confidence\": one of \"high\", \"medium\", \"low\", \"why\": a few words}}.")


class OllamaGone(Exception):
    pass


def say(msg: str) -> None:
    print(msg, flush=True)


def _ask(url: str, model: str, prompt: str, im: Image.Image) -> dict:
    res = ft._post(f"{url.rstrip('/')}/api/generate", {
        "model": model, "prompt": prompt, "images": [ft.jpeg_b64(im)], "stream": False, "format": "json",
        "options": {"temperature": 0}}, timeout=600)
    try:
        ans = json.loads(res.get("response") or "{}")
    except ValueError:
        ans = {}
    return ans if isinstance(ans, dict) else {}


def _label(im: Image.Image, n: int) -> Image.Image:
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, 44, 36), fill=(255, 255, 0))
    d.text((12, 8), str(n), fill=(0, 0, 0))
    return im


def side_by_side(paths: list[str], edge: int = 512) -> Image.Image:
    ims = [_label(ft.load(p, edge), i + 1) for i, p in enumerate(paths)]
    h = max(i.size[1] for i in ims)
    out = Image.new("RGB", (sum(i.size[0] for i in ims) + 16 * (len(ims) - 1), h), (255, 255, 255))
    x = 0
    for i in ims:
        out.paste(i, (x, 0))
        x += i.size[0] + 16
    return out


def grid(paths: list[str], cell: int = 320) -> Image.Image:
    cols = 3 if len(paths) > 4 else 2
    rows = (len(paths) + cols - 1) // cols
    out = Image.new("RGB", (cols * cell, rows * cell), (255, 255, 255))
    for i, p in enumerate(paths):
        im = _label(ft.load(p, cell - 8), i + 1)
        out.paste(im, ((i % cols) * cell, (i // cols) * cell))
    return out


def summary(ans: dict) -> str:
    """Ollama's answer in a few words, for the card."""
    if "skipped" in ans or "error" in ans:
        return str(ans.get("skipped") or "couldn't answer: " + str(ans.get("error")))
    if "category" in ans:
        return f"{ans.get('category') or '?'} ({ans.get('confidence') or '?'})"
    if "same" in ans:
        return f"{ans.get('same') or '?'} ({_conf(ans)})"
    if "groups" in ans:
        n = len(ans.get("groups") or [])
        return f"{n} different photo(s) - keep picture(s) {', '.join(map(str, ans.get('keep') or []))} ({_conf(ans)})"
    if "keep" in ans:
        return f"keep picture(s) {', '.join(map(str, ans.get('keep') or []))} ({_conf(ans)})"
    if "photos" in ans:
        return f"{ans.get('photos')} photo(s) on the page"
    return "?"


def _conf(ans: dict) -> str:
    c = str(ans.get("confidence") or "").lower()
    return c if c in ("high", "medium", "low") else "low"


class Checker:
    def __init__(self, cfg, rtype: str = ""):
        from imagepipe.phase3.run import keeper_actor, p3_schema

        tools = cfg.tools
        self.ollama = (tools.ollama.url, tools.ollama.model) if tools and tools.ollama.url and tools.ollama.model \
            else None
        if self.ollama is None:
            raise ValueError("Ollama isn't set up (Settings > Tools > Ollama URL and model)")
        self.cfg, self.rtype = cfg, rtype
        self.m = Manifest(cfg.manifest, cfg.tz)
        p3_schema(self.m.db)
        self.m.db.executescript(SCHEMA)
        # which copy to keep comes from Step 3's duplicate keeper (#25), not from Ollama's eye (0.15.0, #30)
        self.keeper = keeper_actor(cfg)
        self.ml = ft.ML(tools.ml.url) if tools and tools.ml and tools.ml.url else None

    def close(self):
        if self.keeper.enh_used and self.keeper.enh is not None:
            self.keeper.enh.unload()
        self.keeper.close()
        self.m.close()

    def keep_of(self, fids: list[int]) -> tuple[int, str]:
        """The copy to keep among these photos (the duplicate keeper, #25) and why."""
        rows = [self.keeper.row(f) for f in fids]
        rows = [x for x in rows if x is not None]
        best, why = rows[0], ""
        for other in rows[1:]:
            (k, _kmd), _lose, why = self.keeper.keeper_why(best, other)
            best = k
        return best["id"], why

    def sideways(self, fids: list[int], numbers: dict) -> list[str]:
        """'Image n looks sideways' notes for copies the image model would turn (#30, #33)."""
        if self.ml is None:
            return []
        from imagepipe.phase3 import upright as up
        from imagepipe.phase3.config import Phase3Config

        p3 = self.cfg.phase3 or Phase3Config()
        ims, ok = [], []
        for f in fids:
            path = (self.m.db.execute("SELECT current_path FROM files WHERE id=?", (f,)).fetchone() or [None])[0]
            try:
                ims.append(ft.load(path, 384))
                ok.append(f)
            except Exception:  # noqa: BLE001
                pass
        try:
            res = up.judge_many(self.ml, ims)
        except ft.MLError:
            return []
        word = {90: "turned 90° clockwise", 180: "upside down", 270: "turned 90° anticlockwise"}
        return [f"Image {numbers[f]} looks {'upside down' if j['turn'] == 180 else 'sideways'} (right way up "
                f"{word[j['turn']].replace('upside down', 'turned 180°')})"
                for f, j in zip(ok, res) if j["turn"] and j["margin"] >= p3.upright_review_margin]

    # -- Cur8's recommendation ------------------------------------------------------------------
    def before(self, it: dict, t: str) -> str:
        from imagepipe.phase3.run import endpoint_key, group_recommended

        r = it["rows"][0]
        d = json.loads(r["detail"] or "{}")
        if t == "group":
            keep = d.get("recommend_keep") or [group_recommended(self.m.db, it["rows"])]
            return "keep " + ",".join(map(str, keep))
        if d.get("recommend"):
            return d["recommend"]
        if r["kind"] == "classify":
            return "move:" + endpoint_key(r["proposal"])
        return {"duplicate": "accept", "crop": "accept", "album": "scansplitter", "setaside": "reject"}.get(r["kind"], "")

    # -- one card -------------------------------------------------------------------------------
    def check(self, it: dict, t: str) -> tuple[dict, str, str]:
        """(Ollama's answer, its reason, the recommendation after - '' = unchanged)"""
        from imagepipe.phase3.run import endpoint_key, group_photos

        url, model = self.ollama
        r = it["rows"][0]
        path = lambda fid: (self.m.db.execute("SELECT current_path FROM files WHERE id=?", (fid,)).fetchone() or [None])[0]  # noqa: E731
        if t in ("screenshot", "meme", "document", "uncertain", "setaside"):
            ans = ft.ask_ollama(url, model, ft.load(path(r["file_id"]), 768))
            cat, conf = ans.get("category") or "", ans.get("confidence") or "low"
            if conf not in CONF or not cat:
                return ans, ans.get("why", ""), ""
            if t == "setaside":
                return ans, ans.get("why", ""), "reject" if cat == "photo" else "accept"
            if cat == "photo":
                return ans, ans.get("why", ""), "reject"
            return ans, ans.get("why", ""), "move:" + endpoint_key(CLASSIFY_DEST[cat])
        if t in ("duplicate", "crop"):
            ans = _ask(url, model, PAIR_PROMPT, side_by_side([path(r["file_id"]), path(r["other_id"])]))
            if _conf(ans) not in CONF:
                return ans, str(ans.get("why", "")), ""
            same = str(ans.get("same") or "").lower()
            ans["notes"] = self.sideways([r["file_id"], r["other_id"]], {r["file_id"]: 1, r["other_id"]: 2})
            if same == "different":
                return ans, str(ans.get("why", "")), "reject"
            if same in ("same photo", "crop"):  # Ollama says they're one photo; which copy is the keeper's call
                keep, kwhy = self.keep_of([r["file_id"], r["other_id"]])
                ans["keeper"] = kwhy
                return ans, str(ans.get("why", "")), "swap" if keep == r["file_id"] else "accept"
            return ans, str(ans.get("why", "")), ""
        if t == "group":
            photos = group_photos(it["rows"])
            if len(photos) > GRID_MAX:
                return {"skipped": f"{len(photos)} photos - more than {GRID_MAX} can't be compared in one picture"}, \
                    "too many photos", ""
            ans = _ask(url, model, GRID_PROMPT.format(n=len(photos)), grid([path(f) for f in photos]))
            ans["notes"] = self.sideways(photos, {f: i + 1 for i, f in enumerate(photos)})
            try:  # Ollama says which are the same photo; the keeper picks the copy to keep of each (#30)
                groups = [[photos[int(n) - 1] for n in g if 1 <= int(n) <= len(photos)] for g in ans.get("groups") or []]
            except (TypeError, ValueError):
                groups = []
            groups = [g for g in groups if g]
            seen = [f for g in groups for f in g]
            if _conf(ans) not in CONF or not groups or len(seen) != len(set(seen)):
                return ans, str(ans.get("why", "")), ""
            groups += [[f] for f in photos if f not in seen]   # any it left out: a photo of its own
            keep, whys = [], []
            for g in groups:
                k, kwhy = self.keep_of(g) if len(g) > 1 else (g[0], "")
                keep.append(k)
                if kwhy:
                    whys.append(f"image {photos.index(k) + 1}: {kwhy}")
            ans["keep"] = sorted(photos.index(k) + 1 for k in keep)
            ans["keeper"] = "; ".join(whys)
            return ans, str(ans.get("why", "")), "keep " + ",".join(map(str, sorted(keep)))
        if t == "album":
            ans = ft.ask_ollama_album(url, model, ft.load(path(r["file_id"]), 1024))
            return ans, ans.get("why", ""), "scansplitter" if ans["photos"] >= 2 else "ignore" if ans["photos"] == 1 else ""
        return {"skipped": SKIPPED.get(t, "not checked")}, "", ""

    def store(self, it: dict, t: str, ans: dict, why: str, after: str, changed: bool) -> None:
        """What Ollama said, and any new recommendation, onto the card(s) - never a choice."""
        for c in it["rows"]:
            row = self.m.db.execute("SELECT detail FROM reviews WHERE id=?", (c["id"],)).fetchone()
            d = json.loads(row[0] or "{}") if row else {}
            if changed and t == "group":
                d["recommend_keep"] = [int(x) for x in after[5:].split(",")]
            elif changed:
                d["recommend"] = after
            d["ollama_check"] = {"answer": summary(ans), "why": str(why)[:200], "changed": changed, "at": self.m.now(),
                                 "keeper": str(ans.get("keeper") or "")[:300], "notes": list(ans.get("notes") or [])}
            self.m.db.execute("UPDATE reviews SET detail=? WHERE id=?", (json.dumps(d), c["id"]))

    WAIT_STEP = 60

    def check_waiting(self, it: dict, t: str):
        """check(), and if Ollama isn't answering, wait for it (trying every minute) up to
        phase3.service_wait_minutes - then the run stops (a whole-run problem); it can be carried on later."""
        limit = (self.cfg.phase3.service_wait_minutes if self.cfg.phase3 else 30)
        start = None
        while True:
            try:
                return self.check(it, t)
            except ft.MLDown as exc:
                start = start or time.monotonic()
                waited = (time.monotonic() - start) / 60
                if waited >= limit:
                    raise OllamaGone(f"Ollama hasn't answered for {limit} min ({exc})") from exc
                say(f"Ollama isn't answering - waiting up to {limit} min, trying every minute")
                time.sleep(self.WAIT_STEP)

    # -- the run --------------------------------------------------------------------------------
    def run(self) -> dict:
        from imagepipe.phase3.run import REVIEW_TYPES, item_type, review_items

        db = self.m.db
        last = db.execute("SELECT * FROM ollama_check_runs WHERE rtype=? ORDER BY id DESC LIMIT 1",
                          (self.rtype,)).fetchone()
        if last is not None and last["finished_at"] is None:
            run_id = last["id"]
            done = {r[0] for r in db.execute("SELECT card_id FROM ollama_checks WHERE run_id=?", (run_id,))}
            say(f"Carrying on the re-check started {last['started_at']} ({len(done):,} card(s) already checked)")
        else:
            run_id = db.execute("INSERT INTO ollama_check_runs (rtype, model, started_at) VALUES (?, ?, ?)",
                                (self.rtype, self.ollama[1], self.m.now())).lastrowid
            db.commit()
            done = set()
        items = [it for it in review_items(db, "pending", rtype=self.rtype)
                 if not all(c["choice"] for c in it["rows"]) and it["rows"][0]["id"] not in done]
        what = REVIEW_TYPES.get(self.rtype, "every type") if self.rtype else "every type"
        say(f"Re-checking {len(items):,} waiting card(s) without a choice ({what}) with Ollama ({self.ollama[1]}). "
            "Only Cur8's recommendation can change - no choices are made and nothing moves.")
        out_dir = self.cfg.reports_dir / "ollama-recheck"
        out_dir.mkdir(parents=True, exist_ok=True)
        report = out_dir / f"ollama-recheck-{self.rtype or 'all'}-{datetime.now(self.cfg.tz):%Y%m%d-%H%M%S}.csv"
        stats = {"checked": 0, "changed": 0, "skipped": 0, "failed": 0}
        status = "finished"
        with open(report, "w", newline="", encoding="utf-8") as fh, \
                Progress(f"Ollama re-check {self.rtype or 'all'}", total=len(items), unit="cards") as prog:
            w = csv.writer(fh)
            w.writerow(["card", "type", "pipeline_id", "other_pipeline_id", "before", "ollama_answer", "why", "after",
                        "changed"])
            try:
                for it in items:
                    t = item_type(it)
                    r = it["rows"][0]
                    prog.update(extra=f"card {r['id']} ({t})")
                    before = self.before(it, t)
                    try:
                        ans, why, after = self.check_waiting(it, t)
                    except OllamaGone:
                        raise
                    except (ft.MLError, OSError, ValueError) as exc:
                        ans, why, after = {"error": str(exc)[:200]}, "", ""
                        stats["failed"] += 1
                    if "skipped" in ans:
                        stats["skipped"] += 1
                    changed = bool(after) and after != before
                    self.store(it, t, ans, why, after, changed)
                    stats["changed"] += 1 if changed else 0
                    stats["checked"] += 1
                    db.execute("INSERT INTO ollama_checks (run_id, card_id, rtype, file_id, other_id, before, answer, "
                               "why, after, changed, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (run_id, r["id"], t, r["file_id"], r["other_id"], before, json.dumps(ans),
                                str(why)[:300], after or before, 1 if changed else 0, self.m.now()))
                    db.commit()
                    pid = lambda fid: (db.execute("SELECT pipeline_id FROM files WHERE id=?", (fid,)).fetchone() or [""])[0] if fid else ""  # noqa: E731
                    w.writerow([r["id"], t, pid(r["file_id"]), pid(r["other_id"]), before, json.dumps(ans),
                                str(why)[:300], after or before, "yes" if changed else "no"])
                    fh.flush()
                db.execute("UPDATE ollama_check_runs SET finished_at=? WHERE id=?", (self.m.now(), run_id))
                db.commit()
            except KeyboardInterrupt:
                status = "interrupted"
                db.commit()
                say("Stopped. What was checked is kept; the next re-check of the same type carries on from here.")
            except OllamaGone as exc:
                status = "error"
                db.commit()
                say(f"ERROR: {exc}. What was checked is kept; the next re-check of the same type carries on from here.")
        say(f"Checked {stats['checked']:,}: recommendation changed on {stats['changed']:,}, not applicable "
            f"{stats['skipped']:,}, Ollama couldn't answer {stats['failed']:,}")
        say(f"Report: {report}")
        return {"status": status, **stats, "report": str(report)}


def run_ollama_recheck(cfg, rtype: str = "") -> dict:
    from imagepipe.step5.gpu import gpu_turn

    with gpu_turn(cfg, "Ollama re-check"):  # Ollama, cur8-ml and cur8-enhance: one GPU job at a time
        c = Checker(cfg, rtype)
        try:
            return c.run()
        finally:
            c.close()
