"""Faces for Step 5 (0.14.0, #11): Cur8 matches faces itself and asks on the People tab.

- Faces are found and fingerprinted by cur8-enhance (ArcFace). Face areas already in a photo (PhotoPrism's named
  faces, your digiKam work) teach Cur8 who is who: a found face over a named area takes that name.
- A new face is auto-tagged when it is at least `face_auto` alike (cosine similarity) to someone's named faces;
  from `face_suggest` up it gets an "Is this ...?" card; anything else waits in a group of look-alike faces.
- Every face that isn't auto-tagged gets a state on the People tab: Name, Ignore face (the area isn't written and it
  isn't suggested again) or Leave unnamed (the area is written without a name). A photo waits until every face in it
  has a state. Choices are saved on click; files are only written by Step 5's final write.
- Families are set per person; a photo gets the family keywords of everyone in it.
"""

from __future__ import annotations

import json

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS p5_people (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS p5_families (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS p5_person_families (
    person_id INTEGER NOT NULL,
    family_id INTEGER NOT NULL,
    PRIMARY KEY (person_id, family_id)
);
CREATE TABLE IF NOT EXISTS p5_faces (
    id          INTEGER PRIMARY KEY,
    file_id     INTEGER NOT NULL,
    x REAL, y REAL, w REAL, h REAL,   -- top-left corner and size, shares of the upright picture
    emb         BLOB,                 -- ArcFace, float32, L2-normalised (NULL: an area with no face found in it)
    det         REAL,
    source      TEXT,                 -- detected | existing (an area already in the file)
    region      TEXT,                 -- the area as it was in the file (existing)
    person_id   INTEGER,
    state       TEXT NOT NULL,        -- pending | named | auto | ignored | unnamed | photo-moved
    suggest_id  INTEGER,              -- "Is this ...?"
    sim         REAL,
    group_id    INTEGER,
    created_at  TEXT,
    decided_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_p5_faces_file ON p5_faces (file_id);
CREATE INDEX IF NOT EXISTS idx_p5_faces_state ON p5_faces (state);
CREATE TABLE IF NOT EXISTS p5_face_no (face_id INTEGER, person_id INTEGER, PRIMARY KEY (face_id, person_id));
CREATE TABLE IF NOT EXISTS p5_face_apart (face_id INTEGER, group_id INTEGER, PRIMARY KEY (face_id, group_id));
CREATE TABLE IF NOT EXISTS p5_moves (file_id INTEGER PRIMARY KEY, dest TEXT NOT NULL, at TEXT);
"""
NAMED = ("named", "auto")
DONE = ("named", "auto", "ignored", "unnamed")


def schema(db) -> None:
    db.executescript(SCHEMA)


def now(db) -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")


def vec(blob) -> np.ndarray | None:
    return None if blob is None else np.frombuffer(blob, dtype=np.float32)


def blob(emb) -> bytes | None:
    if not emb:
        return None
    v = np.asarray(emb, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return (v / n if n else v).astype(np.float32).tobytes()


def person(db, name: str, create: bool = True) -> int | None:
    name = " ".join(str(name or "").split())
    if not name:
        raise ValueError("a name can't be empty")
    r = db.execute("SELECT id FROM p5_people WHERE name=?", (name,)).fetchone()
    if r:
        return r[0]
    if not create:
        return None
    return db.execute("INSERT INTO p5_people (name, created_at) VALUES (?, ?)", (name, now(db))).lastrowid


def family(db, name: str) -> int:
    name = " ".join(str(name or "").split())
    if not name:
        raise ValueError("a family name can't be empty")
    r = db.execute("SELECT id FROM p5_families WHERE name=?", (name,)).fetchone()
    return r[0] if r else db.execute("INSERT INTO p5_families (name) VALUES (?)", (name,)).lastrowid


# -- areas in the file -------------------------------------------------------------------------------
def upright(box, o) -> tuple:
    """A box in the stored picture -> the same box in the picture turned upright (EXIF orientation o)."""
    x, y, w, h = box
    return {2: (1 - x - w, y, w, h), 3: (1 - x - w, 1 - y - h, w, h), 4: (x, 1 - y - h, w, h), 5: (y, x, h, w),
            6: (1 - y - h, x, h, w), 7: (1 - y - h, 1 - x - w, h, w), 8: (y, 1 - x - w, h, w)}.get(o or 1, box)


def stored(box, o) -> tuple:
    """The other way: a box in the upright picture -> the stored picture (MWG areas are in the stored picture)."""
    return upright(box, {6: 8, 8: 6}.get(o or 1, o or 1))


def region_boxes(regions: dict | None, orientation: int | None = 1) -> list[dict]:
    """MWG face areas (centre x/y, normalised, stored picture) as [{name, box: (x, y, w, h) top-left in the upright
    picture, raw}]."""
    out = []
    for r in (regions or {}).get("RegionList") or []:
        a = r.get("Area") or {}
        try:
            cx, cy, w, h = (float(a.get(k)) for k in ("X", "Y", "W", "H"))
        except (TypeError, ValueError):
            continue
        if (r.get("Type") or "Face") != "Face" or w <= 0 or h <= 0:
            continue
        out.append({"name": (r.get("Name") or "").strip(), "box": upright((cx - w / 2, cy - h / 2, w, h), orientation),
                    "raw": r})
    return out


def iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def add_photo(db, file_id: int, found: list[dict], regions: dict | None, orientation: int | None = 1) -> list[int]:
    """Store the faces cur8-enhance found in one photo, joined with the areas already in the file. Named areas
    give their face a name (state named); areas with no face found are kept as they are. Returns new face ids."""
    if db.execute("SELECT 1 FROM p5_faces WHERE file_id=?", (file_id,)).fetchone():
        return []  # already done (a re-run)
    areas = region_boxes(regions, orientation)
    used: set[int] = set()
    ids = []
    t = now(db)
    for f in found:
        box = tuple(float(v) for v in f["box"])
        best, bi = 0.0, None
        for i, a in enumerate(areas):
            if i not in used and iou(box, a["box"]) > best:
                best, bi = iou(box, a["box"]), i
        pid, state, src, raw = None, "pending", "detected", None
        if bi is not None and best >= 0.3:
            used.add(bi)
            a = areas[bi]
            src, raw = "existing", json.dumps(a["raw"])
            if a["name"]:
                pid, state = person(db, a["name"]), "named"
            else:
                state = "unnamed"  # an area left unnamed before stays so (you can still name it)
        ids.append(db.execute(
            "INSERT INTO p5_faces (file_id, x, y, w, h, emb, det, source, region, person_id, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (file_id, *box, blob(f.get("emb")), f.get("score"), src, raw, pid, state, t)).lastrowid)
    for i, a in enumerate(areas):  # areas no face was found in: written back unchanged
        if i in used:
            continue
        pid = person(db, a["name"]) if a["name"] else None
        ids.append(db.execute(
            "INSERT INTO p5_faces (file_id, x, y, w, h, emb, source, region, person_id, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, 'existing', ?, ?, ?, ?)",
            (file_id, *a["box"], json.dumps(a["raw"]), pid, "named" if pid else "unnamed", t)).lastrowid)
    return ids


# -- matching ------------------------------------------------------------------------------------------
class Known:
    """Everyone's named / auto-tagged faces, for matching."""

    def __init__(self, db):
        rows = db.execute("SELECT id, person_id, emb FROM p5_faces WHERE state IN ('named', 'auto') AND emb IS NOT "
                          "NULL AND person_id IS NOT NULL").fetchall()
        self.people = np.array([r[1] for r in rows], dtype=np.int64)
        self.m = np.stack([vec(r[2]) for r in rows]) if rows else np.zeros((0, 512), np.float32)

    def best(self, emb: np.ndarray, skip: set[int]) -> tuple[int | None, float]:
        """(person, similarity) of the closest person's closest face, leaving out `skip` (answered No)."""
        if not len(self.people) or emb is None or self.m.shape[1] != emb.shape[0]:
            return None, 0.0
        sims = self.m @ emb
        best_p, best_s = None, 0.0
        for p in np.unique(self.people):
            if int(p) in skip:
                continue
            s = float(sims[self.people == p].max())
            if s > best_s:
                best_p, best_s = int(p), s
        return best_p, best_s


def match(db, s5, face_ids: list[int] | None = None) -> dict:
    """Pending detected faces: auto-tagged, suggested, or left for a group. Returns counts."""
    known = Known(db)
    where = "state='pending' AND emb IS NOT NULL AND suggest_id IS NULL"
    params: list = []
    if face_ids is not None:
        if not face_ids:
            return {}
        where += f" AND id IN ({','.join('?' * len(face_ids))})"
        params = list(face_ids)
    out = {"auto": 0, "suggested": 0, "unknown": 0}
    for fid, e in db.execute(f"SELECT id, emb FROM p5_faces WHERE {where}", params).fetchall():
        no = {r[0] for r in db.execute("SELECT person_id FROM p5_face_no WHERE face_id=?", (fid,))}
        p, s = known.best(vec(e), no)
        if p is not None and s >= s5.face_auto:
            db.execute("UPDATE p5_faces SET person_id=?, state='auto', sim=?, decided_at=? WHERE id=?",
                       (p, round(s, 4), now(db), fid))
            out["auto"] += 1
        elif p is not None and s >= s5.face_suggest:
            db.execute("UPDATE p5_faces SET suggest_id=?, sim=? WHERE id=?", (p, round(s, 4), fid))
            out["suggested"] += 1
        else:
            out["unknown"] += 1
    regroup(db, s5)
    return out


def regroup(db, s5) -> None:
    """Unknown faces (no suggestion) without a group join the most alike group (centroid at least face_group, and
    not one they were removed from), or start a new one."""
    rows = db.execute("SELECT id, emb, group_id FROM p5_faces WHERE state='pending' AND suggest_id IS NULL AND emb "
                      "IS NOT NULL").fetchall()
    groups: dict[int, list] = {}
    loose = []
    for fid, e, g in rows:
        (groups.setdefault(g, []).append(vec(e)) if g is not None else loose.append((fid, vec(e))))
    cents = {g: (np.mean(v, axis=0) / max(np.linalg.norm(np.mean(v, axis=0)), 1e-9)) for g, v in groups.items()}
    next_id = (db.execute("SELECT COALESCE(MAX(group_id), 0) FROM p5_faces").fetchone()[0] or 0) + 1
    for fid, e in loose:
        apart = {r[0] for r in db.execute("SELECT group_id FROM p5_face_apart WHERE face_id=?", (fid,))}
        best, bs = None, 0.0
        for g, c in cents.items():
            if g in apart:
                continue
            s = float(c @ e)
            if s > bs:
                best, bs = g, s
        if best is None or bs < s5.face_group:
            best, next_id = next_id, next_id + 1
            cents[best] = e
        db.execute("UPDATE p5_faces SET group_id=? WHERE id=?", (best, fid))


# -- the People tab ------------------------------------------------------------------------------------
def _face(r, db=None) -> dict:
    return {"id": r["id"], "file_id": r["file_id"], "box": [r["x"], r["y"], r["w"], r["h"]], "state": r["state"],
            "person_id": r["person_id"], "sim": r["sim"]}


def people(db) -> list[dict]:
    out = []
    fams = {}
    for pid, name in db.execute("SELECT pf.person_id, f.name FROM p5_person_families pf JOIN p5_families f ON "
                                "f.id = pf.family_id ORDER BY f.name"):
        fams.setdefault(pid, []).append(name)
    for r in db.execute("SELECT p.id, p.name, COUNT(x.id) AS n, SUM(x.state='auto') AS auto, MIN(CASE WHEN "
                        "x.emb IS NOT NULL THEN x.id END) AS face FROM p5_people p LEFT JOIN p5_faces x ON "
                        "x.person_id = p.id AND x.state IN ('named', 'auto') GROUP BY p.id ORDER BY p.name"):
        out.append({"id": r[0], "name": r[1], "faces": r[2], "auto": r[3] or 0, "face": r[4],
                    "families": fams.get(r[0], [])})
    return out


def listing(db, view: str, offset: int = 0, limit: int = 25, person_id: int | None = None) -> dict:
    """view: suggest ("Is this ...?" cards), groups (look-alike unknown faces), person (one person's faces)."""
    counts = {
        "suggest": db.execute("SELECT COUNT(*) FROM p5_faces WHERE state='pending' AND suggest_id IS NOT NULL")
        .fetchone()[0],
        "groups": db.execute("SELECT COUNT(DISTINCT group_id) FROM p5_faces WHERE state='pending' AND suggest_id IS "
                             "NULL").fetchone()[0],
        "faces_waiting": db.execute("SELECT COUNT(*) FROM p5_faces WHERE state='pending'").fetchone()[0],
        "photos_waiting": db.execute("SELECT COUNT(DISTINCT file_id) FROM p5_faces WHERE state='pending'")
        .fetchone()[0],
    }
    items = []
    if view == "suggest":
        rows = db.execute("SELECT x.*, p.name AS pname FROM p5_faces x JOIN p5_people p ON p.id = x.suggest_id WHERE "
                          "x.state='pending' ORDER BY x.suggest_id, x.sim DESC LIMIT ? OFFSET ?", (limit, offset))
        for r in rows.fetchall():
            ex = [e[0] for e in db.execute("SELECT id FROM p5_faces WHERE person_id=? AND state IN ('named', 'auto') "
                                           "AND emb IS NOT NULL ORDER BY state='named' DESC, id LIMIT 6",
                                           (r["suggest_id"],))]
            items.append({"type": "suggest", "face": _face(r), "person": {"id": r["suggest_id"], "name": r["pname"]},
                          "examples": ex, "sim": r["sim"]})
        total = counts["suggest"]
    elif view == "groups":
        gs = db.execute("SELECT group_id, COUNT(*) AS n FROM p5_faces WHERE state='pending' AND suggest_id IS NULL "
                        "GROUP BY group_id ORDER BY n DESC, group_id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        for g, n in gs:
            faces = [_face(r) for r in db.execute("SELECT * FROM p5_faces WHERE state='pending' AND suggest_id IS NULL "
                                                  "AND group_id IS ? ORDER BY id LIMIT 60", (g,))]
            items.append({"type": "group", "group": g, "count": n, "faces": faces})
        total = counts["groups"]
    else:
        rows = db.execute("SELECT * FROM p5_faces WHERE person_id=? AND state IN ('named', 'auto') ORDER BY "
                          "state='auto' DESC, id LIMIT ? OFFSET ?", (person_id, limit, offset)).fetchall()
        items = [_face(r) for r in rows]
        total = db.execute("SELECT COUNT(*) FROM p5_faces WHERE person_id=? AND state IN ('named', 'auto')",
                           (person_id,)).fetchone()[0]
    return {"items": items, "total": total, "counts": counts, "people": people(db),
            "families": [r[0] for r in db.execute("SELECT name FROM p5_families ORDER BY name")]}


def act(db, s5, body: dict, move_ok=None) -> dict:
    """One People tab action, saved at once (nothing is written into files here). Returns {"ok", "message"}."""
    a = str(body.get("action") or "")
    t = now(db)
    face_ids = [int(x) for x in body.get("faces") or ([body["face"]] if body.get("face") else [])]
    if body.get("group") is not None:  # a whole group card: every face waiting in it
        face_ids = [r[0] for r in db.execute("SELECT id FROM p5_faces WHERE state='pending' AND suggest_id IS NULL AND "
                                             "group_id=?", (int(body["group"]),))]
    marks = ",".join("?" * len(face_ids)) or "NULL"
    msg = ""
    if a in ("name", "yes"):
        if a == "yes":
            r = db.execute("SELECT suggest_id FROM p5_faces WHERE id=?", (face_ids[0],)).fetchone()
            if not r or not r[0]:
                raise ValueError("that face has no suggestion")
            pid = r[0]
        else:
            pid = person(db, body.get("name"))
        n = db.execute(f"UPDATE p5_faces SET person_id=?, state='named', suggest_id=NULL, group_id=NULL, decided_at=? "
                       f"WHERE id IN ({marks})", (pid, t, *face_ids)).rowcount
        msg = f"{n} face(s) named"
        rematch(db, s5)
    elif a in ("ignore", "unnamed"):
        n = db.execute(f"UPDATE p5_faces SET state=?, person_id=NULL, suggest_id=NULL, group_id=NULL, decided_at=? "
                       f"WHERE id IN ({marks})", ("ignored" if a == "ignore" else "unnamed", t, *face_ids)).rowcount
        msg = f"{n} face(s) {'ignored' if a == 'ignore' else 'left unnamed'}"
    elif a == "no":  # not this person: never suggested for them again; joins a group of unknown faces
        for fid in face_ids:
            r = db.execute("SELECT suggest_id FROM p5_faces WHERE id=?", (fid,)).fetchone()
            if r and r[0]:
                db.execute("INSERT OR IGNORE INTO p5_face_no (face_id, person_id) VALUES (?, ?)", (fid, r[0]))
            db.execute("UPDATE p5_faces SET suggest_id=NULL, sim=NULL, group_id=NULL WHERE id=?", (fid,))
        match(db, s5, face_ids)
        msg = "not suggested for that person again"
    elif a == "remove":  # out of its group: recorded, so it isn't grouped with those faces again
        for fid in face_ids:
            r = db.execute("SELECT group_id FROM p5_faces WHERE id=?", (fid,)).fetchone()
            if r and r[0] is not None:
                db.execute("INSERT OR IGNORE INTO p5_face_apart (face_id, group_id) VALUES (?, ?)", (fid, r[0]))
            db.execute("UPDATE p5_faces SET group_id=NULL WHERE id=?", (fid,))
        regroup(db, s5)
        msg = "taken out of the group"
    elif a == "unassign":  # a wrong auto-tag / name: back to waiting, never suggested for that person again
        for fid in face_ids:
            r = db.execute("SELECT person_id FROM p5_faces WHERE id=?", (fid,)).fetchone()
            if r and r[0]:
                db.execute("INSERT OR IGNORE INTO p5_face_no (face_id, person_id) VALUES (?, ?)", (fid, r[0]))
            db.execute("UPDATE p5_faces SET person_id=NULL, state='pending', suggest_id=NULL, group_id=NULL, "
                       "sim=NULL WHERE id=?", (fid,))
            db.execute("UPDATE p5_files SET final_at=NULL WHERE file_id=(SELECT file_id FROM p5_faces WHERE id=?)",
                       (fid,))
        match(db, s5, face_ids)
        msg = "back to waiting"
    elif a == "rename":
        pid, name = int(body["person"]), " ".join(str(body.get("name") or "").split())
        other = person(db, name, create=False)
        if other and other != pid:
            return act(db, s5, {"action": "merge", "person": pid, "into": other})
        db.execute("UPDATE p5_people SET name=? WHERE id=?", (name, pid))
        _people_changed(db, [pid])
        msg = f"renamed to {name}"
    elif a == "merge":
        pid, into = int(body["person"]), int(body["into"])
        if pid == into:
            raise ValueError("pick a different person to merge into")
        db.execute("UPDATE p5_faces SET person_id=? WHERE person_id=?", (into, pid))
        db.execute("UPDATE p5_faces SET suggest_id=? WHERE suggest_id=?", (into, pid))
        db.execute("INSERT OR IGNORE INTO p5_person_families (person_id, family_id) SELECT ?, family_id FROM "
                   "p5_person_families WHERE person_id=?", (into, pid))
        db.execute("DELETE FROM p5_person_families WHERE person_id=?", (pid,))
        db.execute("DELETE FROM p5_people WHERE id=?", (pid,))
        _people_changed(db, [into])
        msg = "merged"
    elif a == "families":
        pid = int(body["person"])
        db.execute("DELETE FROM p5_person_families WHERE person_id=?", (pid,))
        for name in body.get("families") or []:
            if str(name).strip():
                db.execute("INSERT OR IGNORE INTO p5_person_families (person_id, family_id) VALUES (?, ?)",
                           (pid, family(db, name)))
        _people_changed(db, [pid])
        msg = "families saved"
    elif a == "rename_family":
        db.execute("UPDATE p5_families SET name=? WHERE id=(SELECT id FROM p5_families WHERE name=?)",
                   (" ".join(str(body.get("name") or "").split()), str(body.get("old") or "")))
        db.execute("UPDATE p5_files SET final_at=NULL WHERE final_at IS NOT NULL AND library_at IS NULL")
        msg = "family renamed"
    elif a == "move_photo":  # Move to on a face card: the whole photo, done by the next Step 5 run
        fid, dest = int(body["file"]), str(body.get("dest") or "")
        if dest and move_ok is not None and not move_ok(dest):
            raise ValueError(f"'{dest}' isn't in the Move to list (Settings > Endpoints)")
        if dest:
            db.execute("INSERT OR REPLACE INTO p5_moves (file_id, dest, at) VALUES (?, ?, ?)", (fid, dest, t))
        else:
            db.execute("DELETE FROM p5_moves WHERE file_id=?", (fid,))
        msg = f"the photo moves to {dest} with the next Step 5 run" if dest else "move cleared"
    else:
        raise ValueError(f"unknown action '{a}'")
    db.commit()
    return {"ok": True, "message": msg}


def rematch(db, s5) -> None:
    """After a name is given: suggestions and unknown faces are checked again against everyone (learning)."""
    db.execute("UPDATE p5_faces SET suggest_id=NULL, sim=NULL WHERE state='pending'")
    match(db, s5)


def _people_changed(db, pids: list[int]) -> None:
    """Photos of these people still in Cur8 get their final write again (names / families changed)."""
    for pid in pids:
        db.execute("UPDATE p5_files SET final_at=NULL WHERE library_at IS NULL AND file_id IN (SELECT file_id FROM "
                   "p5_faces WHERE person_id=?)", (pid,))


# -- the final write -------------------------------------------------------------------------------------
def photo_faces(db, file_id: int) -> tuple[bool, list]:
    """(every face has a state, faces left to right)."""
    rows = db.execute("SELECT x.*, p.name AS pname FROM p5_faces x LEFT JOIN p5_people p ON p.id = x.person_id "
                      "WHERE x.file_id=? AND x.state != 'photo-moved' ORDER BY x.x", (file_id,)).fetchall()
    return all(r["state"] in DONE for r in rows), rows


def final_parts(db, file_id: int, width, height, orientation: int | None = 1) -> dict:
    """What the final write puts in for faces: MWG areas (named / auto with the name, unnamed without, ignored left
    out), People/<Name> tags, family keywords, and the names left to right for the description."""
    ready, rows = photo_faces(db, file_id)
    regions, names, pids = [], [], []
    for r in rows:
        if r["state"] == "ignored":
            continue
        x, y, w, h = stored((r["x"], r["y"], r["w"], r["h"]), orientation)
        reg = {"Type": "Face", "Area": {"X": round(x + w / 2, 6), "Y": round(y + h / 2, 6),
                                        "W": round(w, 6), "H": round(h, 6), "Unit": "normalized"}}
        if r["state"] in NAMED and r["pname"]:
            reg["Name"] = r["pname"]
            if r["pname"] not in names:
                names.append(r["pname"])
                pids.append(r["person_id"])
        regions.append(reg)
    fams = []
    if pids:
        for (name,) in db.execute(f"SELECT DISTINCT f.name FROM p5_person_families pf JOIN p5_families f ON f.id = "
                                  f"pf.family_id WHERE pf.person_id IN ({','.join('?' * len(pids))}) ORDER BY f.name",
                                  pids):
            fams.append(name)
    region = {"AppliedToDimensions": {"W": int(width or 0), "H": int(height or 0), "Unit": "pixel"},
              "RegionList": regions} if regions else None
    return {"ready": ready, "regions": region, "names": names, "families": fams, "had_faces": bool(rows)}
