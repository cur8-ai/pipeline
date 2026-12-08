# Cur8 - notes for Claude

Cur8 (named ImagePipe before 0.11.0) is a repeatable, never-delete pipeline (GPL-3.0) that sorts a very large vault of files and feeds
photos into PhotoPrism/Immich and documents into Paperless. It runs on the owner's home-lab host **amd9** as the
`cur8` container. Repo: https://github.com/cur8-ai/pipeline (the old jjames4017/imagepipe points here). The
Python package is still `imagepipe` (internal); the command is `cur8` (`imagepipe` still works). Read `docs/design.md` (rules and decisions) and `docs/roadmap.md` before changing
behaviour; when code and `docs/design.md` disagree, the doc is the intent. Design every feature for the whole
file pipeline (documents, email, code ...), not just images.

## Layout

- `src/imagepipe/` - `cli.py` (all commands), `config.py` (YAML loader; unknown keys are errors),
  `catalogue.py` + `manifest.py` (SQLite manifest), `detect.py` (type from contents), `ids.py` (pipeline IDs:
  `IP` + 16 Crockford base32), `fspath.py` (non-UTF-8 names), `progress.py`, `notify.py` (Apprise),
  `exiftool.py` (one stay-open exiftool per worker; its stderr is read too), `endpoints.py` (move targets),
  `ppexport.py` (PhotoPrism export), `scansplitter.py` (album pages / photo PDFs)
- `src/imagepipe/triage/` - scan -> plan (dry run) -> apply; own SQLite DB; see `docs/stages/triage.md`
- `src/imagepipe/phase2/` - ID, fingerprints, exact/pixel duplicates, metadata merge; `meta.py` (`safe_write`:
  write a temp copy, check it opens and the ID reads back, then replace), `conflicts.py` (Conflicts tab)
- `src/imagepipe/phase3/` - similar photos / crops / classify (Review tab), `decisions.py` (Process batch), albums
- `src/imagepipe/phase4/` - stage 7 dates, stage 8 location (time neighbours, GeoCLIP, vision guess)
- `src/imagepipe/step5/` - Step 5 (0.14.0): damage check, enhance + score, AI description, faces + People tab
  (`faces.py`), final write (`ops.py`), `gpu.py` (one GPU job at a time across Cur8 - Steps 3, 4, 5 take the turn); Redo Step 5
  (`run.batch_summary` / `run_redo`, 0.14.1)
- `src/imagepipe/phase3/upright.py` (turn photos upright: Step 3 start + Tools > Turn upright, #33) and
  `src/imagepipe/stacks.py` (kept-together photos, `stack/S...` keyword, Stacks view, backfill, #34)
- `src/imagepipe/moving.py` (a photo in the flow moved to any endpoint - Move to on every card, #10) and
  `byname.py` (Tools > Files by name: Send to ScanSplitter #12, Move files #13)
- `src/imagepipe/web/` - `imagepipe serve` web UI (stdlib only); `schema.py` describes every config key for the
  settings form - **add new config keys there too**
- `ml/` - the `cur8-ml` GPU helper image; `enhance/` - the `cur8-enhance` GPU helper image (Step 5)
- `tests/` - generated fixtures only (never personal files); `pytest -q`

## Rules the code must keep

- Never delete an end-point file (photo, PDF, document). Exclusions are moved to `excluded/<reason>/` and logged.
  The only deletions are an archive after every extracted file is verified, and ImagePipe's own temp files.
- Sources are only read by catalogue/scan. Moves: hard link + inode check (same FS) or copy + SHA-256 (across FS);
  never overwrite; interrupted moves are recovered on the next run.
- **One bad file never stops a run**: record it against that file (status `error` + reason) and carry on.
  Only whole-run problems (unmounted source, unwritable destination, no space, a needed service down past its
  wait) stop a run.
- Writes into photos go through `phase2.meta.safe_write` (temp copy, checked, then replaced). The original is
  untouched when anything fails.
- Review and Conflicts choices are only recorded on click; they are done by Process batch per batch.
  One card per photo. People tab choices are saved on click and written into files only by Step 5's final write.
- One GPU job at a time: anything using cur8-ml, cur8-enhance or Ollama runs inside `step5.gpu.gpu_turn`.
- Every phase that can take more than ~30 s shows live progress on stderr (count, rate, and % / ETA once the
  total is known) via `progress.Progress`, from the first moment. Never hide progress or stderr.
- Every action is recorded (actions/events tables and CSV reports under `reports/`).
- Paths stored in SQLite go through `fspath.to_db()`; paths used on disk through `fspath.to_fs()`.
- Time zone default: Australia/Brisbane.

## Workflow

- Work on a branch and open a pull request; merge only when the owner says so.
- Before every build, list the open issues/improvements and ask which to include.
- Before pushing: `pytest -q`, `python -m pyflakes src tests`, `mkdocs build --strict`.
- Bump the version in both `pyproject.toml` and `src/imagepipe/__init__.py`, and update the docs page for any
  behaviour change. **Just before bumping, take the latest main and bump from its version** (other sessions may
  have merged since you started); CI fails a pull request whose version isn't higher than main's (#147).
- Merging to main runs CI and pushes `ghcr.io/cur8-ai/cur8:latest`, `ghcr.io/cur8-ai/cur8-ml:latest` and
  `ghcr.io/cur8-ai/cur8-enhance:latest`.
- Feature requests and fixes for "the next version" are GitHub issues on this repo.

## Deployment (amd9)

From the 0.11.0 move (before it, the same with `imagepipe` in place of `cur8`):

- Compose `/etc/wolfstack/compose/cur8/docker-compose.yml`; config `/appdata/cur8/cur8.yml`
- Runs as 1000:1000, `network_mode: host`, `command: ["serve"]` -> web UI http://10.10.1.30:8020/
- Mounts: `/appdata/cur8` -> `/config` (rw); `/mnt/appdata/imagelibrary/cur8` -> `/data` and at its
  host path; `/wolf-pool/vault` at the same path (rw, single ZFS dataset; filestack at
  `/wolf-pool/vault/filestack` - photos in the flow stay in `filestack/imagepipe`); `/mnt/appdata/imagelibrary`
  read-only for the PhotoPrism export. Environment `CUR8_FILESTACK` (`IMAGEPIPE_FILESTACK` still read).
- After moving the data folder: `cur8 relocate-data --from /mnt/appdata/imagelibrary/imagepipe --to
  /mnt/appdata/imagelibrary/cur8` (dry run first) rewrites the stored paths.
- Update: `cd /etc/wolfstack/compose/cur8 && docker compose pull && docker compose up -d`
