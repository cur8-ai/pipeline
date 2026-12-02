"""Resize ImagePipe's photo boxes in ScanSplitter to the current setting (#142; was "fix boxes", #127).

`imagepipe scansplitter-fix-boxes [--dry-run]` - on pages of ImagePipe's projects that are NOT approved yet:

- boxes ImagePipe 0.9.7-0.9.10 sent (id 'ip<n>', placed by the corner) are moved onto their photos first;
- every box ImagePipe made is resized so it is Settings > Phase 3 > Shrink Ollama's photo boxes (mm) smaller
  than Ollama's original box on every side. The original size is worked out from the shrink kept in the box's id
  (boxes from before 0.11.0: 3 mm), so the setting can go up or down and be applied again without boxes creeping.
- boxes moved or resized by hand in ScanSplitter are left alone (from 0.11.0 the id also holds the box as sent;
  for older boxes that can't be told, which the report says), as are boxes ScanSplitter made itself.

Approved pages are never touched. The dry run changes nothing and writes the same report.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

from imagepipe.progress import Progress
from imagepipe.scansplitter import ScanSplitterDown, ScanSplitterError, fix_old_box, px_per_mm, resize_box

APPROVED = ("approved", "auto_approved")


def say(msg: str) -> None:
    print(msg, flush=True)


def _report(cfg, name: str, header: list[str], rows: list) -> Path:
    out_dir = cfg.reports_dir / "scansplitter"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


# -- fix boxes -------------------------------------------------------------------------------------------
def run_fix_boxes(cfg, dry_run: bool = False) -> dict:
    from imagepipe.phase3.albums import image_scale, shrink_mm
    from imagepipe.sscleanup import Cleanup
    from imagepipe.triage.pdfcheck import page_widths_mm

    c = Cleanup(cfg, dry_run)
    stats: dict[str, int] = {}
    rows: list = []
    status = "finished"

    def bump(k: str, n: int = 1) -> None:
        stats[k] = stats.get(k, 0) + n

    try:
        projects = c.projects()
        if not projects:
            say("No ImagePipe projects in ScanSplitter to look at.")
            return {"status": "finished", "stats": {}}
        if not c.ss.health():
            say("ScanSplitter isn't answering - nothing was changed.")
            return {"status": "finished", "stats": {"scansplitter-down": 1}}
        mm = shrink_mm(cfg)
        # where each scan came from: album page file, or (PDF, page number)
        album_src = {r["scan_id"]: r["file_id"] for r in c.p.m.db.execute(
            "SELECT scan_id, file_id FROM album_splits WHERE scan_id IS NOT NULL")}
        pdf_src: dict[str, tuple[str, int]] = {}
        for r in c.tdb.db.execute("SELECT path, final_path, ss_scans FROM pdf_checks WHERE ss_scans IS NOT NULL"):
            for s in json.loads(r["ss_scans"] or "[]"):
                if s.get("sid"):
                    pdf_src[s["sid"]] = (r["final_path"] or r["path"], int(s.get("page") or 0))
        widths: dict[str, dict[int, float]] = {}
        say(f"{'Dry run: ' if dry_run else ''}resizing ImagePipe's boxes to {mm:g} mm smaller than Ollama's on pages "
            f"not approved yet, in {len(projects):,} project(s)" + (" (nothing will change)" if dry_run else ""))
        with Progress("ScanSplitter projects", total=len(projects), unit="projects") as prog:
            for proj in projects.values():
                prog.set_extra(proj["id"])
                try:
                    live = c.ss.project(proj["id"])
                except ScanSplitterDown:
                    raise
                except ScanSplitterError as exc:
                    rows.append([proj["id"], "", "", "", "skipped", str(exc)[:200]])
                    bump("projects-not-read")
                    prog.update()
                    continue
                name = live.get("name") or proj["id"]
                for scan in live.get("scans") or []:
                    boxes = scan.get("boxes") or []
                    if not any(str(b.get("id", "")).startswith("ip") for b in boxes):
                        continue
                    sid = scan["id"]
                    if scan.get("status") in APPROVED:
                        rows.append([proj["id"], name, sid, "", "left", "approved - left as it is"])
                        bump("approved-pages-left")
                        continue
                    if sid in album_src:
                        f = c.p.row(album_src[sid])
                        dpi, src_w = image_scale(f["current_path"]) if f is not None else (None, None)
                        ppm = px_per_mm(scan, dpi, src_w)
                    elif sid in pdf_src:
                        pdf, page = pdf_src[sid]
                        if pdf not in widths:
                            widths[pdf] = page_widths_mm(Path(pdf)) if Path(pdf).is_file() else {}
                        ppm = px_per_mm(scan, page_width_mm=widths[pdf].get(page))
                    else:
                        ppm = px_per_mm(scan)
                    new, changed = [], 0
                    for b in boxes:
                        moved = fix_old_box(b, mm * ppm, mm)
                        if moved is not None:
                            new.append(moved)
                            changed += 1
                            rows.append([proj["id"], name, sid, b.get("id"), "would be fixed" if dry_run else "fixed",
                                         f"moved onto its photo, {mm:g} mm smaller"])
                            continue
                        resized, why = resize_box(b, ppm, mm)
                        if resized is None:
                            new.append(b)
                            if why == "moved or resized by hand in ScanSplitter":
                                rows.append([proj["id"], name, sid, b.get("id"), "left", why])
                                bump("boxes-left-hand-adjusted")
                            continue
                        new.append(resized)
                        changed += 1
                        rows.append([proj["id"], name, sid, b.get("id"),
                                     "would be resized" if dry_run else "resized", why])
                    if not changed:
                        continue
                    if not dry_run:
                        c.ss.set_boxes(proj["id"], sid, new, scan.get("revision"))
                    bump("pages-would-change" if dry_run else "pages-changed")
                    bump("boxes-would-change" if dry_run else "boxes-changed", changed)
                prog.update()
    except ScanSplitterDown as exc:
        say(f"ScanSplitter stopped answering: {exc} - run it again later (pages done so far stay done)")
        status = "stopped"
    except KeyboardInterrupt:
        status = "interrupted"
        say("Stopped. Pages done so far stay done; running it again carries on.")
    finally:
        c.close()
        if rows:
            say(f"Report: {_report(cfg, 'resize-boxes' + ('-dry' if dry_run else ''), ['project', 'name', 'scan', 'box', 'result', 'why'], rows)}")
    say("Resize boxes: " + (", ".join(f"{v:,} {k}" for k, v in sorted(stats.items())) or "nothing to change"))
    return {"status": status, "stats": stats}
