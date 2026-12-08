"""Command line interface: `imagepipe <command>`."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

from imagepipe import __version__, notify
from imagepipe.config import ConfigError, load_config
from imagepipe.progress import fmt_bytes

log = logging.getLogger("imagepipe")


def _setup_logging(cfg) -> Path:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.log_dir / f"imagepipe-{datetime.now(cfg.tz):%Y%m%d}.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return path


def _pick_source(cfg, name: str | None):
    if name:
        return cfg.source(name)
    if len(cfg.sources) == 1:
        return cfg.sources[0]
    names = ", ".join(s.name for s in cfg.sources) or "(none configured)"
    raise ConfigError(f"Choose a source with --source. Configured sources: {names}")


def cmd_catalogue(cfg, args) -> int:
    from imagepipe.catalogue import CatalogueAbort, run_catalogue
    from imagepipe.reports import write_reports

    source = _pick_source(cfg, args.source)
    try:
        result = run_catalogue(cfg, source.name, retry_errors=args.retry_errors)
    except CatalogueAbort as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        log.error(str(exc))
        notify.send(cfg.notify, "error", f"ImagePipe catalogue stopped: {source.name}", str(exc), "failure")
        return 2
    except Exception as exc:
        log.exception("Catalogue failed")
        notify.send(cfg.notify, "error", f"ImagePipe catalogue failed: {source.name}", repr(exc), "failure")
        raise

    print("Writing reports...", file=sys.stderr, flush=True)
    out = write_reports(cfg, source)
    print((out / "summary.md").read_text(encoding="utf-8"))
    print(f"Reports written to: {out}", file=sys.stderr)

    body = (f"{result.get('read', 0):,} files read, {result.get('read_errors', 0):,} errors, "
            f"{result.get('missing', 0):,} missing. Scanned {result.get('scanned', 0):,} files "
            f"({fmt_bytes(result.get('scanned_bytes', 0))}).")
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", f"ImagePipe catalogue finished: {source.name}", body, "success")
        return 0
    notify.send(cfg.notify, "error", f"ImagePipe catalogue interrupted: {source.name}", body, "warning")
    return 130


def cmd_report(cfg, args) -> int:
    from imagepipe.reports import write_reports

    out = write_reports(cfg, _pick_source(cfg, args.source))
    print((out / "summary.md").read_text(encoding="utf-8"))
    print(f"Reports written to: {out}", file=sys.stderr)
    return 0


def cmd_export_csv(cfg, args) -> int:
    from imagepipe.reports import export_csv

    out = export_csv(cfg, _pick_source(cfg, args.source), Path(args.output) if args.output else None)
    print(f"CSV written to: {out}", file=sys.stderr)
    return 0


def cmd_status(cfg, args) -> int:
    from imagepipe import status as stx

    if getattr(args, "save", False):
        r = stx.save(cfg)
        print(stx.to_markdown(r["status"]))
        print(f"Report saved: {r['markdown']} and {r['csv']}", file=sys.stderr)
        return 0
    print(stx.to_markdown(stx.build(cfg)))
    return 0

def cmd_relocate_data(cfg, args) -> int:
    from imagepipe.relocate_data import relocate

    paths = [Path(cfg.manifest)] + ([Path(cfg.triage.database)] if cfg.triage is not None else [])
    try:
        relocate(paths, args.old, args.new, args.dry_run)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_notify_test(cfg, args) -> int:
    if not cfg.notify.enabled:
        print("Notifications are not configured (notify.apprise_url and notify.apprise_key).", file=sys.stderr)
        return 1
    events = cfg.notify.events
    cfg.notify.events = ["test"]
    ok = notify.send(cfg.notify, "test", "ImagePipe test", "If you can read this, notifications work.", "info")
    cfg.notify.events = events
    print("Sent." if ok else "Failed - see the log for the reason.", file=sys.stderr)
    return 0 if ok else 1


# ---------------------------------------------------------------- triage
def _triage_cfg(cfg):
    if cfg.triage is None:
        raise ConfigError("There is no 'triage:' section in the config file. See config.example.yml.")
    tc = cfg.triage
    tc.log_dir.mkdir(parents=True, exist_ok=True)
    path = tc.log_dir / f"triage-{datetime.now(cfg.tz):%Y%m%d}.log"
    if not any(getattr(h, "baseFilename", None) == str(path) for h in log.handlers):
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    return tc


def cmd_triage_scan(cfg, args) -> int:
    from imagepipe.triage.scan import TriageAbort, run_scan

    tc = _triage_cfg(cfg)
    sources = [tc.source(args.source)] if args.source else tc.sources
    code = 0
    for source in sources:
        try:
            result = run_scan(cfg, source, reread="ext" if args.reread_ext else args.reread,
                              reread_ext=[args.reread_ext] if args.reread_ext else None)
        except TriageAbort as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            log.error(str(exc))
            notify.send(cfg.notify, "error", f"Triage scan stopped: {source.name}", str(exc), "failure")
            return 2
        body = (f"{result.get('read', 0):,} files read, {result.get('read_problems', 0):,} with problems, "
                f"{result.get('missing', 0):,} missing. Scanned {result.get('scanned', 0):,} files "
                f"({fmt_bytes(result.get('scanned_bytes', 0))}).")
        if result.get("exif_damaged"):
            body += (f" {result['exif_damaged']:,} images have damaged EXIF (harmless: the images are fine, "
                     f"some EXIF details such as the date may be missing).")
        print(f"Source '{source.name}': {body}", file=sys.stderr)
        if result["status"] != "finished":
            notify.send(cfg.notify, "error", f"Triage scan interrupted: {source.name}", body, "warning")
            return 130
        notify.send(cfg.notify, "finished", f"Triage scan finished: {source.name}", body, "success")
    print("Next: imagepipe triage plan", file=sys.stderr)
    return code


def cmd_triage_plan(cfg, args) -> int:
    from imagepipe.triage.plan import run_plan

    _triage_cfg(cfg)
    result = run_plan(cfg)
    if result["status"] != "finished":
        return 130
    out = Path(result["report"])
    print((out / "summary.md").read_text(encoding="utf-8"))
    print(f"Plan written to: {out} (plan.csv lists every file)", file=sys.stderr)
    return 0


def cmd_triage_apply(cfg, args) -> int:
    from imagepipe.triage.apply import run_apply
    from imagepipe.triage.reports import write_apply_report
    from imagepipe.triage.scan import TriageAbort

    tc = _triage_cfg(cfg)
    try:
        result = run_apply(cfg, limit=args.limit)
    except TriageAbort as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        log.error(str(exc))
        notify.send(cfg.notify, "error", "Triage apply stopped", str(exc), "failure")
        return 2
    except Exception as exc:
        log.exception("Triage apply failed")
        notify.send(cfg.notify, "error", "Triage apply failed", repr(exc), "failure")
        raise
    path = write_apply_report(cfg, result)
    print(path.read_text(encoding="utf-8"))
    print(f"Report: {path}  |  Action log: {tc.reports_dir / 'actions.csv'}", file=sys.stderr)
    stats = result.get("stats", {})
    body = (f"{sum(v for k, v in stats.items() if k.startswith('moved:')):,} files moved, "
            f"{stats.get('archives-extracted', 0):,} archives extracted, {stats.get('errors', 0):,} errors, "
            f"{result.get('still_planned', 0):,} still planned.")
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", "Triage apply finished", body, "success")
        return 0
    notify.send(cfg.notify, "error", "Triage apply interrupted", body, "warning")
    return 130


def cmd_triage_dedupe(cfg, args) -> int:
    from imagepipe.triage.dedupe import run_dedupe

    _triage_cfg(cfg)
    name = "Triage find duplicates (dry run)" if args.dry_run else "Triage remove duplicates"
    after = " - nothing moved" if args.dry_run else ""
    try:
        result = run_dedupe(cfg, dry_run=args.dry_run)
    except Exception as exc:
        log.exception("Remove duplicates failed")
        print(f"ERROR: {exc}", file=sys.stderr)
        notify.send(cfg.notify, "error", f"{name} failed{after}", str(exc), "failure")
        return 2
    body = ", ".join(f"{v:,} {k}" for k, v in sorted(result["stats"].items())) or "no duplicates"
    print(("Dry run - nothing moved: " if args.dry_run else "Remove duplicates: ") + body)
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", f"{name} finished{after}", body, "success")
        return 0
    notify.send(cfg.notify, "error", f"{name} interrupted{after}", body, "warning")
    return 130


def cmd_triage_reprocess_pdfs(cfg, args) -> int:
    from imagepipe.triage.pdfcheck import run_reprocess

    _triage_cfg(cfg)
    name = "Triage reprocess PDFs (dry run)" if args.dry_run else "Triage reprocess PDFs"
    after = " - nothing changed" if args.dry_run else ""
    try:
        result = run_reprocess(cfg, args.project, dry_run=args.dry_run)
    except Exception as exc:
        log.exception("Reprocess failed")
        print(f"ERROR: {exc}", file=sys.stderr)
        notify.send(cfg.notify, "error", f"{name} failed{after}", str(exc), "failure")
        return 2
    body = ", ".join(f"{v:,} {k}" for k, v in sorted(result["stats"].items())) or "nothing to reprocess"
    print(("Dry run - nothing changed: " if args.dry_run else "Reprocess: ") + body)
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", f"{name} finished{after}", body, "success")
        return 0
    notify.send(cfg.notify, "error", f"{name} interrupted{after}", body, "warning")
    return 130


def cmd_triage_pdf_projects(cfg, args) -> int:
    from imagepipe.triage.pdfcheck import projects

    _triage_cfg(cfg)
    rows = projects(cfg)
    if not rows:
        print("No ScanSplitter projects recorded.")
    for p in rows:
        print(f"{p['id']}  {p['name'] or '-'}  {p['pdfs']:,} PDFs, {p['pages']:,} pages, {p['waiting']:,} waiting")
    return 0


def cmd_triage_check_pdfs(cfg, args) -> int:
    from imagepipe.triage.pdfcheck import run_pdf_check

    tc = _triage_cfg(cfg)
    try:
        result = run_pdf_check(cfg, limit=args.limit)
    except Exception as exc:
        log.exception("PDF check failed")
        print(f"ERROR: {exc}", file=sys.stderr)
        notify.send(cfg.notify, "error", "Triage PDF check failed", str(exc), "failure")
        return 2
    stats = result["stats"]
    print("PDF check: " + (", ".join(f"{v:,} {k}" for k, v in sorted(stats.items())) or "nothing to do"))
    print(f"Every move and export is in {tc.reports_dir / 'actions.csv'}", file=sys.stderr)
    body = ", ".join(f"{v:,} {k}" for k, v in sorted(stats.items())) or "nothing to do"
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", "Triage PDF check finished", body, "success")
        return 0
    notify.send(cfg.notify, "error", "Triage PDF check interrupted", body, "warning")
    return 130


def cmd_triage_status(cfg, args) -> int:
    from imagepipe.triage.reports import status_text

    _triage_cfg(cfg)
    print(status_text(cfg))
    return 0


def cmd_triage_export(cfg, args) -> int:
    from imagepipe.triage.reports import export_csv

    _triage_cfg(cfg)
    out = export_csv(cfg, Path(args.output) if args.output else None)
    print(f"CSV written to: {out}", file=sys.stderr)
    return 0


def cmd_triage_relocate(cfg, args) -> int:
    from imagepipe.triage.relocate import run_relocate

    tc = _triage_cfg(cfg)
    print(("Dry run - nothing moves.\n" if args.dry_run else "") + "From the old folders:\n" +
          "".join(f"  {k}: {v}\n" for k, v in tc.legacy_destinations.items()) +
          f"to the filestack: {tc.filestack}/sorted/", file=sys.stderr)
    res = run_relocate(cfg, dry_run=args.dry_run)
    print(", ".join(f"{v:,} {k}" for k, v in res.items() if k != "folder") or "nothing to do")
    print(f"Every file is listed in {res['folder']}/moves.csv")
    if res.get("copied"):
        print(f"WARNING: {res['copied']:,} files were copied instead of linked - the old folders and the filestack "
              "are on different mounts in the container. Moves still checked by SHA-256.", file=sys.stderr)
    if not args.dry_run and not res.get("error"):
        print("Next: run `imagepipe triage plan` again (files planned before used the old folders).", file=sys.stderr)
    return 1 if res.get("error") else 0


# ---------------------------------------------------------------- PhotoPrism export
def cmd_photoprism_export(cfg, args) -> int:
    from imagepipe.ppexport import PhotoPrismError, run_export

    try:
        result = run_export(cfg, dry_run=args.dry_run, limit=args.limit)
    except (PhotoPrismError, ConfigError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        log.exception("PhotoPrism export failed")
        notify.send(cfg.notify, "error", "PhotoPrism export failed", repr(exc), "failure")
        return 2
    name = "PhotoPrism export (dry run)" if args.dry_run else "PhotoPrism export"
    body = ", ".join(f"{v:,} {k}" for k, v in sorted(result["stats"].items())) or "nothing to do"
    print(("Dry run - nothing copied: " if args.dry_run else "PhotoPrism export: ") + body)
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", f"{name} finished" + (" - nothing copied" if args.dry_run else ""),
                    body, "success")
        return 0
    notify.send(cfg.notify, "error", f"{name} interrupted" + (" - nothing copied" if args.dry_run else ""),
                body, "warning")
    return 130


# ---------------------------------------------------------------- phase 2
def cmd_phase2_run(cfg, args) -> int:
    from imagepipe.phase2.run import Phase2Error, run_phase2

    if cfg.triage is not None:
        _triage_cfg(cfg)
    if args.dry_run:
        if args.find_only:
            print("ERROR: --dry-run can't be combined with --find-only", file=sys.stderr)
            return 2
        from imagepipe.phase2.dryrun import dry_run
        try:
            res = dry_run(cfg, batch=args.batch, count=None if args.all else (args.count or 1))
        except Phase2Error as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        body = f"{len(res['batches'])} batch(es): " + (", ".join(f"{v:,} {k}" for k, v in sorted(res["stats"].items()))
                                                       or "nothing to do")
        print("Dry run - nothing moved: " + body)
        notify.send(cfg.notify, "finished", "ImagePipe phase 2 finished - dry run, nothing moved", body, "success")
        return 0
    if args.count is not None or args.all:
        if args.batch or args.find_only:
            print("ERROR: --count/--all can't be combined with --batch or --find-only", file=sys.stderr)
            return 2
        if args.count is not None and args.count < 1:
            print("ERROR: --count must be 1 or more", file=sys.stderr)
            return 2
        from imagepipe.phase2.run import run_batches
        try:
            res = run_batches(cfg, None if args.all else args.count)
        except Phase2Error as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        body = f"{len(res['batches'])} batch(es)" + (f" ({res['batches'][0]} to {res['batches'][-1]})"
                                                     if res["batches"] else "") + ": " + \
            (", ".join(f"{v:,} {k}" for k, v in sorted(res["stats"].items())) or "nothing to do")
        print(body)
        if res["status"] == "finished":
            notify.send(cfg.notify, "finished", "ImagePipe phase 2 batches finished", body, "success")
            return 0
        notify.send(cfg.notify, "error", f"ImagePipe phase 2 batches {res['status']}", body, "warning")
        return 130 if res["status"] == "interrupted" else 1
    try:
        result = run_phase2(cfg, batch=args.batch, find_only=args.find_only)
    except Phase2Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        log.exception("Phase 2 failed")
        notify.send(cfg.notify, "error", "ImagePipe phase 2 failed", repr(exc), "failure")
        raise
    stats = result["stats"]
    body = f"Batch {result['batch'] or '(none)'}: " + (", ".join(f"{v:,} {k}" for k, v in sorted(stats.items()))
                                                      or "nothing to do")
    print(body)
    if result["status"] == "finished":
        notify.send(cfg.notify, "finished", "ImagePipe phase 2 finished", body, "success")
        return 0
    notify.send(cfg.notify, "error", "ImagePipe phase 2 interrupted", body, "warning")
    return 130


def cmd_phase2_status(cfg, args) -> int:
    from imagepipe.phase2.run import status_text

    print(status_text(cfg))
    return 0


def cmd_phase3_run(cfg, args) -> int:
    from imagepipe.phase2.run import Phase2Error
    from imagepipe.phase3.features import MLError
    from imagepipe.phase3.run import run_phase3

    if cfg.triage is not None:
        _triage_cfg(cfg)
    count = None if args.all else (args.count or 1)
    if count is not None and count < 1:
        print("ERROR: --count must be 1 or more", file=sys.stderr)
        return 2
    name = "ImagePipe phase 3 (dry run)" if args.dry_run else "ImagePipe phase 3"
    after = " - nothing moved" if args.dry_run else ""
    try:
        res = run_phase3(cfg, dry_run=args.dry_run, batch=args.batch, count=None if args.batch else count)
    except (Phase2Error, MLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        notify.send(cfg.notify, "error", f"{name} couldn't start", str(exc), "failure")
        return 2
    except Exception as exc:
        log.exception("Phase 3 failed")
        notify.send(cfg.notify, "error", f"{name} failed", repr(exc), "failure")
        raise
    body = f"{len(res['batches'])} batch(es)" + (f" ({res['batches'][0]} to {res['batches'][-1]})" if res["batches"]
                                                 else "") + ": " + \
        (", ".join(f"{v:,} {k}" for k, v in sorted(res["stats"].items())) or "nothing to do")
    print(("Dry run - nothing moved: " if args.dry_run else "") + body)
    if res["status"] == "finished":
        notify.send(cfg.notify, "finished", f"{name} finished{after}", body, "success")
        return 0
    word = "stopped - Ollama or cur8-ml not answering" if res["status"] == "stopped" else "interrupted"
    notify.send(cfg.notify, "error", f"{name} {word}{after}", body, "warning")
    return 130


def cmd_phase3_process(cfg, args) -> int:
    from imagepipe.phase2.run import Phase2Error
    from imagepipe.phase3.decisions import NotReady, process

    if cfg.triage is not None:
        _triage_cfg(cfg)
    try:
        res = process(cfg, args.scope, args.batch or "", args.field or "", getattr(args, "type", None) or "")
    except (NotReady, Phase2Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    body = f"{res['done']:,} done, {res['failed']:,} couldn't be done"
    title = f"Cur8 {args.scope} processed" + (f" ({args.type})" if getattr(args, "type", None) else
                                             f" ({args.batch})" if args.batch else "")
    notify.send(cfg.notify, "finished" if res["status"] == "finished" else "error", title, body,
                "success" if not res["failed"] and res["status"] == "finished" else "warning")
    return 0 if res["status"] == "finished" else 130


def cmd_phase3_setaside_cards(cfg, args) -> int:
    from imagepipe.phase3.setaside import make_cards

    if cfg.triage is not None:
        _triage_cfg(cfg)
    make_cards(cfg)
    return 0


def cmd_phase3_recheck_keepers(cfg, args) -> int:
    from imagepipe.phase3.keepers import run_keeper_recheck

    try:
        res = run_keeper_recheck(cfg, args.type or "")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0 if res["status"] == "finished" else 1


def cmd_phase3_ollama_recheck(cfg, args) -> int:
    from imagepipe.phase3.ollamacheck import run_ollama_recheck

    try:
        res = run_ollama_recheck(cfg, args.type or "")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    notify.send(cfg.notify, "finished" if res["status"] == "finished" else "error", "Cur8 Ollama re-check",
                f"{res['checked']:,} checked, {res['changed']:,} recommendation(s) changed",
                "success" if res["status"] == "finished" else "warning")
    return {"finished": 0, "interrupted": 130}.get(res["status"], 1)


def cmd_phase4_run(cfg, args) -> int:
    from imagepipe.phase4.run import run_phase4

    if cfg.triage is not None:
        _triage_cfg(cfg)
    count = None if args.all else (args.count or 1)
    name = "ImagePipe phase 4 (dry run)" if args.dry_run else "ImagePipe phase 4"
    try:
        res = run_phase4(cfg, dry_run=args.dry_run, batch=args.batch, count=None if args.batch else count)
    except Exception as exc:
        log.exception("Phase 4 failed")
        notify.send(cfg.notify, "error", f"{name} failed", repr(exc), "failure")
        raise
    body = f"{len(res['batches'])} batch(es): " + (", ".join(f"{v:,} {k}" for k, v in sorted(res["stats"].items()))
                                                     or "nothing to do")
    notify.send(cfg.notify, "finished", f"{name} {res['status']}", body, "success")
    return 0 if res["status"] == "finished" else 130


def cmd_phase4_geotest(cfg, args) -> int:
    from imagepipe.phase4.run import run_geotest

    return 0 if run_geotest(cfg, args.count)["status"] == "finished" else 130


def cmd_phase3_recheck(cfg, args) -> int:
    from imagepipe.phase3.recheck import run_recheck

    if cfg.triage is not None:
        _triage_cfg(cfg)
    res = run_recheck(cfg, args.scope, args.dry_run)
    return 0 if res["status"] == "finished" else 130


def cmd_ss_fix_boxes(cfg, args) -> int:
    from imagepipe.boxfix import run_fix_boxes

    if cfg.triage is not None:
        _triage_cfg(cfg)
    return 0 if run_fix_boxes(cfg, args.dry_run)["status"] == "finished" else 130




def cmd_ss_cleanup(cfg, args) -> int:
    from imagepipe.sscleanup import run_cleanup

    if cfg.triage is not None:
        _triage_cfg(cfg)
    res = run_cleanup(cfg, args.dry_run)
    return 0 if res["status"] == "finished" else 130


def cmd_step5_run(cfg, args) -> int:
    from imagepipe.step5.run import run_step5

    if cfg.triage is not None:
        _triage_cfg(cfg)
    count = None if args.all else (args.count or 1)
    try:
        res = run_step5(cfg, batch=args.batch, count=None if args.batch else count)
    except Exception as exc:
        log.exception("Step 5 failed")
        notify.send(cfg.notify, "error", "Cur8 Step 5 failed", repr(exc), "failure")
        raise
    body = f"{len(res['batches'])} batch(es): " + (", ".join(f"{v:,} {k}" for k, v in sorted(res["stats"].items()))
                                                     or "nothing to do")
    notify.send(cfg.notify, "finished", f"Cur8 Step 5 {res['status']}", body, "success")
    return 0 if res["status"] == "finished" else 130


def cmd_step5_enhance_test(cfg, args) -> int:
    from imagepipe.step5.run import run_enhance_test

    if cfg.triage is not None:
        _triage_cfg(cfg)
    return 0 if run_enhance_test(cfg, args.count)["status"] == "finished" else 130


def cmd_step5_aeye_scan(cfg, args) -> int:
    from imagepipe.step5.run import run_aeye_scan

    if cfg.triage is not None:
        _triage_cfg(cfg)
    return 0 if run_aeye_scan(cfg, args.count)["status"] == "finished" else 130


def cmd_stacks_backfill(cfg, args) -> int:
    from imagepipe.stacks import backfill

    return 0 if backfill(cfg)["status"] == "finished" else 1


def cmd_stacks_process(cfg, args) -> int:
    from imagepipe.stacks import process

    if cfg.triage is not None:
        _triage_cfg(cfg)
    return 0 if not process(cfg)["failed"] else 1


def cmd_upright_scan(cfg, args) -> int:
    from imagepipe.phase3.upright import scan

    _triage_cfg(cfg)
    if not args.folder and not args.name:
        print("Give --folder PATH (inside the filestack) or --name NAME (repeatable).")
        return 1
    res = scan(cfg, args.folder or "", args.name or [])
    return 0 if res["status"] == "finished" else 1


def cmd_upright_turn(cfg, args) -> int:
    from imagepipe.phase3.upright import turn_picked

    _triage_cfg(cfg)
    res = turn_picked(cfg)
    return 0 if not res["failed"] else 1


def cmd_step5_redo(cfg, args) -> int:
    from imagepipe.step5.run import batch_summary, run_redo

    if cfg.triage is not None:
        _triage_cfg(cfg)
    names = list(args.batch or [])
    if args.missing:
        names += [b["name"] for b in batch_summary(cfg) if b["missing"]]
    if not names:
        print("No batches given (--batch NAME, or --missing for every batch missing enhancement or faces).")
        return 1
    res = run_redo(cfg, names)
    return 0 if res["status"] == "finished" else 130


def cmd_step5_status(cfg, args) -> int:
    from imagepipe.step5.run import status_text

    print(status_text(cfg))
    return 0


def cmd_ss_send(cfg, args) -> int:
    from imagepipe.byname import send_to_scansplitter

    if cfg.triage is not None:
        _triage_cfg(cfg)
    res = send_to_scansplitter(cfg, args.name)
    return 0 if res["status"] == "finished" else 130


def cmd_move_files(cfg, args) -> int:
    from imagepipe import byname

    if cfg.triage is not None:
        _triage_cfg(cfg)
    found = byname.find(cfg, args.name)
    for n in found["missing"]:
        print(f"Not found: {n}")
    items = [{"kind": e["kind"], "id": e["id"], "dest": args.to} for e in found["found"]]
    for e in found["found"]:
        print(f"{e['name']}: {e['where']} -> {args.to}")
    if not items:
        return 0
    res = byname.move(cfg, items)
    print(f"{res['moved']} moved" + (f", {len(res['failed'])} not moved" if res["failed"] else "") +
          f". Report: {res['report']}")
    for f in res["failed"]:
        print(f"  {f.get('path') or f.get('id')}: {f['why']}")
    return 0 if not res["failed"] else 1


def cmd_phase3_fetch_albums(cfg, args) -> int:
    from imagepipe.phase3.albums import run_fetch

    if cfg.triage is not None:
        _triage_cfg(cfg)
    stats = run_fetch(cfg)
    print(", ".join(f"{v:,} {k}" for k, v in sorted(stats.items())) or "Nothing to fetch")
    return 0


def cmd_phase3_status(cfg, args) -> int:
    from imagepipe.phase3.run import status_text

    print(status_text(cfg))
    return 0


def cmd_phase2_ready(cfg, args) -> int:
    from imagepipe.phase2.checks import ready_check

    res = ready_check(cfg, args.batch)
    print(f"{res['checked']:,} checked: {res['ready']:,} ready, {res['not_ready']:,} not ready")
    print(f"Report: {res['report']}", file=sys.stderr)
    return 0




def cmd_layered_find(cfg, args) -> int:
    from imagepipe import layered

    roots = [Path(p) for p in (args.path or [])]
    for name in args.source or []:
        roots.append(Path(cfg.source(name).path))
    if not roots:
        roots = [Path(s.path) for s in cfg.sources]
    missing = [str(r) for r in roots if not r.is_dir()]
    if missing:
        print(f"Not a folder: {', '.join(missing)}", file=sys.stderr)
        return 2
    layered.find(roots, cfg.reports_dir / "layered", cfg.tz)
    return 0


def cmd_layered_render(cfg, args) -> int:
    from imagepipe import layered

    out = Path(args.out) if args.out else cfg.reports_dir / "layered" / "renders"
    failed = 0
    for f in args.files:
        try:
            dest, how = layered.render(f, out)
            print(f"{f}\n  -> {dest}  ({how})")
        except layered.MissingDependency as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001 - report and carry on with the next file
            failed += 1
            print(f"{f}\n  !! could not render: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1 if failed else 0


def cmd_layered_move(cfg, args) -> int:
    from imagepipe import layered

    tc = getattr(cfg, "triage", None)
    root = Path(args.root) if args.root else (tc.bucket_dir("images") if tc else None)
    to = Path(args.to) if args.to else (tc.bucket_dir("specials") if tc else None)
    if root is None or to is None:
        print("Give --root and --to (no triage section configured).", file=sys.stderr)
        return 2
    csv_path = Path(args.csv)
    if not csv_path.is_file():
        print(f"No such file: {csv_path}", file=sys.stderr)
        return 2
    t = None
    if tc is not None and not args.dry_run and Path(tc.database).is_file():
        from imagepipe.triage import db as tdb

        t = tdb.TriageDB(tc.database, cfg.tz, tc.reports_dir / "actions.csv")
    print(f"{'Dry run - nothing moves. ' if args.dry_run else ''}From {root}\n  to {to}", file=sys.stderr)
    try:
        res = layered.move_listed(csv_path, root, to, cfg.reports_dir / "layered", cfg.tz, args.dry_run, t)
    finally:
        if t is not None:
            t.close()
    print(", ".join(f"{v:,} {k}" for k, v in res.items() if k != "folder") or "nothing to do")
    print(f"Every file is listed in {res['folder']}/moves.csv")
    return 1 if res.get("error") else 0


def cmd_serve(args) -> int:
    from imagepipe.config import default_config_path
    from imagepipe.web.server import serve

    path = Path(args.config or default_config_path())
    return serve(path, args.host, args.port)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cur8", description="Cur8 - the file curator (sorts the vault; photos first)")
    p.add_argument("--version", action="version", version=f"imagepipe {__version__}")
    p.add_argument("-c", "--config", help="config file (default: $CUR8_CONFIG, else /config/cur8.yml; "
                   "/config/imagepipe.yml and $IMAGEPIPE_CONFIG are still read)")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("catalogue", help="read-only inventory of a source folder")
    c.add_argument("--source", help="source name from the config")
    c.add_argument("--retry-errors", action="store_true", help="also re-read files that failed last time")
    c.set_defaults(func=cmd_catalogue)

    r = sub.add_parser("report", help="regenerate the catalogue reports")
    r.add_argument("--source")
    r.set_defaults(func=cmd_report)

    e = sub.add_parser("export-csv", help="write every catalogued file to one CSV")
    e.add_argument("--source")
    e.add_argument("--output", help="output file (default: in reports_dir)")
    e.set_defaults(func=cmd_export_csv)

    s = sub.add_parser("status", help="every step, the services and free space - the same as the Status tab (#141)")
    s.add_argument("--save", action="store_true", help="also save it as a report (Markdown + CSV) under reports/status")
    s.set_defaults(func=cmd_status)

    rd = sub.add_parser("relocate-data", help="after Cur8's data folder moved: rewrite the paths stored in the "
                        "manifest and triage database from the old folder to the new one (#143)")
    rd.add_argument("--from", dest="old", required=True, help="the old folder, e.g. /mnt/appdata/imagelibrary/imagepipe")
    rd.add_argument("--to", dest="new", required=True, help="the new folder, e.g. /mnt/appdata/imagelibrary/cur8")
    rd.add_argument("--dry-run", action="store_true", help="count what would change; change nothing")
    rd.set_defaults(func=cmd_relocate_data)

    n = sub.add_parser("notify-test", help="send a test notification through Apprise")
    n.set_defaults(func=cmd_notify_test)

    w = sub.add_parser("serve", help="run the web UI (settings, jobs, reports)")
    w.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    w.add_argument("--port", type=int, default=8020, help="port (default: 8020)")
    w.set_defaults(func=None)

    t = sub.add_parser("triage", help="sort mixed folder trees: scan, plan (dry run), apply")
    tsub = t.add_subparsers(dest="triage_command", required=True)
    ts = tsub.add_parser("scan", help="read-only inventory of the triage sources")
    ts.add_argument("--source", help="one triage source (default: all)")
    rr = ts.add_mutually_exclusive_group()
    rr.add_argument("--reread-problems", dest="reread", action="store_const", const="problems",
                    help="also read again every file that had a read problem last time")
    rr.add_argument("--reread-ext", metavar="TYPES",
                    help="also read again every file of these types, e.g. eml or eml,msg")
    rr.add_argument("--reread-all", dest="reread", action="store_const", const="all",
                    help="read every file again, ignoring the unchanged check")
    ts.set_defaults(func=cmd_triage_scan)
    tp = tsub.add_parser("plan", help="decide destinations and names; writes a dry-run report, moves nothing")
    tp.set_defaults(func=cmd_triage_plan)
    ta = tsub.add_parser("apply", help="carry out the plan: move, extract archives, write tags")
    ta.add_argument("--limit", type=int, help="stop after this many files/archives (for a trial run)")
    ta.set_defaults(func=cmd_triage_apply)
    tdd = tsub.add_parser("dedupe", help="keep one copy of each set of identical files; move the others to "
                          "sorted/excluded/triage-duplicate")
    tdd.add_argument("--dry-run", action="store_true", help="only write the report of what would happen")
    tdd.set_defaults(func=cmd_triage_dedupe)
    trp = tsub.add_parser("reprocess-pdfs", help="re-export the pages of a ScanSplitter project approved again since "
                          "they were exported; earlier photos go to sorted/excluded/pdf-reprocessed")
    trp.add_argument("--project", required=True, help="ScanSplitter project id (see 'triage pdf-projects')")
    trp.add_argument("--dry-run", action="store_true", help="only list the pages that would be re-exported")
    trp.set_defaults(func=cmd_triage_reprocess_pdfs)
    tpp = tsub.add_parser("pdf-projects", help="the ScanSplitter projects Check PDFs made")
    tpp.set_defaults(func=cmd_triage_pdf_projects)
    tc_ = tsub.add_parser("check-pdfs", help="sort the PDFs in sorted/documents into documents, photo scans "
                          "(split by ScanSplitter) and uncertain")
    tc_.add_argument("--limit", type=int, help="check at most this many new PDFs (for a trial run); PDFs waiting "
                     "for review in ScanSplitter are still followed up")
    tc_.set_defaults(func=cmd_triage_check_pdfs)
    tst = tsub.add_parser("status", help="counts by status and bucket, recent runs")
    tst.set_defaults(func=cmd_triage_status)
    tr = tsub.add_parser("relocate", help="move already-sorted files from the old folders (before 0.4) into the filestack")
    tr.add_argument("--dry-run", action="store_true", help="list what would move; move nothing")
    tr.set_defaults(func=cmd_triage_relocate)
    te = tsub.add_parser("export-csv", help="write every file in the triage database to one CSV")
    te.add_argument("--output")
    te.set_defaults(func=cmd_triage_export)

    ppx = sub.add_parser("photoprism-export", help="copy PhotoPrism's originals into imagepipe/intake/photoprism with "
                         "your albums, faces, favourites, captions and edits written into the copies")
    ppx.add_argument("--dry-run", action="store_true", help="only write the report of what would be copied/written")
    ppx.add_argument("--limit", type=int, help="only the first N photos (for a trial run; other files aren't looked at)")
    ppx.set_defaults(func=cmd_photoprism_export)

    p2 = sub.add_parser("phase2", help="stages 1, 2 and 4: month batches, IDs, exact duplicates, conflicts")
    p2sub = p2.add_subparsers(dest="phase2_command", required=True)
    pr = p2sub.add_parser("run", help="find new photos, make batches, and take one batch through stages 1, 2 and 4")
    pr.add_argument("--batch", help="this batch (default: the one in progress, else the oldest waiting)")
    pr.add_argument("--find-only", action="store_true", help="only find photos and make batches; move nothing")
    pr.add_argument("--dry-run", action="store_true", help="report what the run would do to the batch(es); "
                    "move, rename and write nothing (#145)")
    many = pr.add_mutually_exclusive_group()
    many.add_argument("--count", type=int, help="run this many batches one after another")
    many.add_argument("--all", action="store_true", help="run every waiting batch one after another")
    pr.set_defaults(func=cmd_phase2_run)
    ps = p2sub.add_parser("status", help="batches, photos by status, conflicts waiting")
    ps.set_defaults(func=cmd_phase2_status)
    prc = p2sub.add_parser("ready-check", help="what each processed photo still needs before the library")
    prc.add_argument("--batch", help="one batch (default: all)")
    prc.set_defaults(func=cmd_phase2_ready)

    p3 = sub.add_parser("phase3", help="stage 5 (classify), stage 6 (similar duplicates), RAW working copies")
    p3sub = p3.add_subparsers(dest="phase3_cmd", required=True)
    p3r = p3sub.add_parser("run", help="take phase 2's finished batches through phase 3")
    p3r.add_argument("--dry-run", action="store_true", help="decide and report only (Review tab); move nothing")
    p3r.add_argument("--batch", help="this batch only")
    many = p3r.add_mutually_exclusive_group()
    many.add_argument("--count", type=int, help="this many batches (default 1)")
    many.add_argument("--all", action="store_true", help="every batch waiting")
    p3r.set_defaults(func=cmd_phase3_run)
    p3p = p3sub.add_parser("process", help="do the choices saved on the Review or Conflicts tab (Review: one type, "
                           "the chosen cards only; Conflicts: refused while any card has no choice)")
    p3p.add_argument("--scope", choices=("reviews", "conflicts"), required=True)
    p3p.add_argument("--batch", help="this batch only (default: every batch)")
    p3p.add_argument("--field", choices=("date", "gps", "write"), help="conflicts: only this kind")
    from imagepipe.phase3.run import REVIEW_TYPES

    p3p.add_argument("--type", choices=tuple(REVIEW_TYPES), help="reviews: only this type of card (0.13.0)")
    p3p.set_defaults(func=cmd_phase3_process)
    p3f = p3sub.add_parser("fetch-albums", help="export album pages approved in ScanSplitter into sorted/images")
    p3f.set_defaults(func=cmd_phase3_fetch_albums)
    p3r = p3sub.add_parser("recheck", help="re-check waiting Review/Conflicts cards made under older rules (#124)")
    p3r.add_argument("--scope", choices=("reviews", "conflicts"), default="reviews")
    p3r.add_argument("--dry-run", action="store_true", help="change nothing; list what would happen")
    p3r.set_defaults(func=cmd_phase3_recheck)
    p3sa = p3sub.add_parser("setaside-cards", help="a Review card for each camera photo in excluded/06-screenshot "
                            "(nothing moves until you choose)")
    p3sa.set_defaults(func=cmd_phase3_setaside_cards)
    p3o = p3sub.add_parser("ollama-recheck", help="show every waiting Review card without a choice to Ollama again; "
                           "only Cur8's recommendation can change (0.13.0)")
    p3o.add_argument("--type", choices=tuple(REVIEW_TYPES), help="only this type of card (default: every type)")
    p3o.set_defaults(func=cmd_phase3_ollama_recheck)
    p3k = p3sub.add_parser("recheck-keepers", help="run today's duplicate keeper again on every waiting duplicate, crop "
                           "and group card - only the recommendation changes (0.15.1)")
    p3k.add_argument("--type", choices=("duplicate", "crop", "group"), help="only this type (default: all three)")
    p3k.set_defaults(func=cmd_phase3_recheck_keepers)
    p3s = p3sub.add_parser("status", help="batches done, reviews waiting")
    p3s.set_defaults(func=cmd_phase3_status)

    p4 = sub.add_parser("phase4", help="stage 7 dates and stage 8 location (#130)")
    p4sub = p4.add_subparsers(dest="p4cmd", required=True)
    p4r = p4sub.add_parser("run", help="dates, then location, for batches phase 3 has finished")
    p4r.add_argument("--dry-run", action="store_true", help="write nothing; report what would happen")
    p4r.add_argument("--batch", help="one batch by name")
    p4r.add_argument("--count", type=int, help="this many batches (default 1)")
    p4r.add_argument("--all", action="store_true", help="every batch waiting")
    p4r.set_defaults(func=cmd_phase4_run)
    p4g = p4sub.add_parser("geotest", help="test GeoCLIP on scans with a known place vs camera photos with GPS")
    p4g.add_argument("--count", type=int, default=200, help="photos per group (default 200)")
    p4g.set_defaults(func=cmd_phase4_geotest)

    st = sub.add_parser("stacks", help="Stacks: similar photos you kept, linked (0.15.0, #34)")
    stsub = st.add_subparsers(dest="stcmd", required=True)
    stb = stsub.add_parser("backfill", help="one-off: stacks from every decision made before 0.15.0, and the keyword "
                           "into photos Step 5 has already written")
    stb.set_defaults(func=cmd_stacks_backfill)
    stp = stsub.add_parser("process", help="do the Merge / Move picked in the Stacks view")
    stp.set_defaults(func=cmd_stacks_process)

    up = sub.add_parser("upright", help="Tools > Turn upright: look at photos by folder or name, then turn the ones "
                        "picked (0.15.0, #33)")
    upsub = up.add_subparsers(dest="upcmd", required=True)
    ups = upsub.add_parser("scan", help="read-only: which photos the image model would turn (the list on the Tools tab)")
    ups.add_argument("--folder", help="a folder inside the filestack (sub-folders included)")
    ups.add_argument("--name", action="append", help="a file name, pipeline ID or original name (repeatable)")
    ups.set_defaults(func=cmd_upright_scan)
    upt = upsub.add_parser("turn", help="turn every photo picked on the last Turn upright list")
    upt.set_defaults(func=cmd_upright_turn)

    s5 = sub.add_parser("step5", help="Step 5: enhance, describe, faces (#11)")
    s5sub = s5.add_subparsers(dest="s5cmd", required=True)
    s5r = s5sub.add_parser("run", help="enhance, describe and faces for batches Step 4 has finished")
    s5r.add_argument("--batch", help="one batch by name")
    s5r.add_argument("--count", type=int, help="this many batches (default 1)")
    s5r.add_argument("--all", action="store_true", help="every batch waiting")
    s5r.set_defaults(func=cmd_step5_run)
    s5t = s5sub.add_parser("enhance-test", help="random photos through enhancement and scoring; changes nothing")
    s5t.add_argument("--count", type=int, help="photos (default: Settings > Step 5 > test_count, 200)")
    s5t.set_defaults(func=cmd_step5_enhance_test)
    s5a = s5sub.add_parser("aeye-scan", help="read-only: descriptions and keywords in a sample, grouped by pattern")
    s5a.add_argument("--count", type=int, default=500, help="photos to look at (default 500)")
    s5a.set_defaults(func=cmd_step5_aeye_scan)
    s5d = s5sub.add_parser("redo", help="Step 5 again for finished batches (the parts their photos missed, #16)")
    s5d.add_argument("--batch", action="append", help="a batch by name (repeatable)")
    s5d.add_argument("--missing", action="store_true", help="every finished batch missing enhancement or faces")
    s5d.set_defaults(func=cmd_step5_redo)
    s5s = s5sub.add_parser("status", help="batches done and waiting, faces on the People tab")
    s5s.set_defaults(func=cmd_step5_status)

    ssc = sub.add_parser("scansplitter-cleanup", help="delete finished ImagePipe projects from ScanSplitter; pages "
                         "of projects deleted before they finished go back to the Review tab (#125)")
    ssc.add_argument("--dry-run", action="store_true", help="change nothing; list what would happen")
    ssc.set_defaults(func=cmd_ss_cleanup)
    ssf = sub.add_parser("scansplitter-fix-boxes", help="resize ImagePipe's boxes in ScanSplitter to the current "
                         "Shrink Ollama's photo boxes setting, on pages not approved yet (#142)")
    ssf.add_argument("--dry-run", action="store_true", help="change nothing; list what would happen")
    ssf.set_defaults(func=cmd_ss_fix_boxes)

    sss = sub.add_parser("scansplitter-send", help="send pictures by name to a new ScanSplitter project, handled "
                         "like album pages (#12)")
    sss.add_argument("--name", action="append", required=True, help="file name, ID or original name (repeatable)")
    sss.set_defaults(func=cmd_ss_send)
    mvf = sub.add_parser("move-files", help="move files by name to an endpoint, e.g. excluded/18-junk (#13)")
    mvf.add_argument("--name", action="append", required=True, help="file name, ID or original name (repeatable)")
    mvf.add_argument("--to", required=True, help="endpoint: sorted/<category>, excluded/<folder> or "
                     "quarantine/<folder> (one in Settings > Endpoints)")
    mvf.set_defaults(func=cmd_move_files)

    lay = sub.add_parser("layered", help="layered TIFFs and Photoshop files: review list, working copies")
    lsub = lay.add_subparsers(dest="layered_command", required=True)
    lf = lsub.add_parser("find", help="list PSD/PSB files and layered or unreadable TIFFs for review (read-only)")
    lf.add_argument("--source", action="append", help="a catalogue source (repeatable; default: all)")
    lf.add_argument("--path", action="append", help="any folder to search instead (repeatable)")
    lf.set_defaults(func=cmd_layered_find)
    lr = lsub.add_parser("render", help="make a full-resolution JPEG/PNG working copy of PSD/PSB/TIFF files")
    lr.add_argument("files", nargs="+")
    lr.add_argument("--out", help="folder for the working copies (default: <reports_dir>/layered/renders)")
    lr.set_defaults(func=cmd_layered_render)
    lm = lsub.add_parser("move", help="move every file in a 'layered find' CSV aside, keeping its folders")
    lm.add_argument("--csv", required=True, help="the layered.csv from 'imagepipe layered find'")
    lm.add_argument("--to", help="where to (default: <filestack>/sorted/specials)")
    lm.add_argument("--root", help="the folder the paths are under (default: <filestack>/sorted/images)")
    lm.add_argument("--dry-run", action="store_true", help="list what would move; move nothing")
    lm.set_defaults(func=cmd_layered_move)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "serve":  # starts even with a broken config, so it can be fixed in the UI
        return cmd_serve(args)
    try:
        cfg = load_config(args.config)
        _setup_logging(cfg)
        return args.func(cfg, args)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
