# Roadmap

Cur8 is built in phases. Each phase is tested on the generated test set,
then on a small real drop, before the next begins.

| Phase | Contents | Status |
|---|---|---|
| 1 | Foundation (config, manifest, logging, progress, Apprise notifications, Docker, CI, docs) and **Catalogue** | Done (0.1) |
| 1b | **Triage**: sort mixed folder trees (photos, documents, archives, everything else) into Cur8's inbox, a document staging folder, sorted type folders or quarantine, with renaming, archive extraction and a full action log | Done (0.2) |
| 1c | **Web UI**: settings form and raw YAML editor, run every command with live progress and stop, plan review, action log, reports | Done (0.3) |
| 2 | Feeder (copies from read-only sources, throttled by free space; extracts image files from zip archives, recording `<zip> → <member>` as the source), Google Takeout JSON reader (restores dates and GPS kept only in Takeout's `.json` files), stages 1-4 (inbox, ID check + fingerprint, PDFs via ScanSplitter, exact dupes), excluded folders + CSV log, cross-dataset copy-verify-remove, status web page | In progress (0.5): stages 1, 2 and 4, Takeout dates/GPS, excluded folders + CSV log, conflict review, decode/orientation/burst/low-res flags and the ready check are built; PDFs moved to triage (`check-pdfs`). Not yet: feeder from read-only sources, cross-dataset copy |
| 3 | Stage 5 classify (SigLIP/CLIP, OCR, vision tiebreak), stage 6 similar dupes (rotation/crop aware, keeper scoring, metadata merge), RAW working copies, small-image recheck | Done (0.9.x): plus album pages via ScanSplitter, the Review tab |
| 4 | Stage 7 dates, stage 8 location (time neighbours, GeoCLIP, vision guess) | Built (0.10.0) - see [Phase 4](stages/phase4.md) |
| 5 | **Step 5**: partial-corruption check, enhancement with quality scores and a face check (viewer for close calls), AI description and tags (Ollama) with the final document check and blurry/accidental cards, faces matched by Cur8 with the People tab (names, Ignore face, Leave unnamed, groups, families), one final write. New `cur8-enhance` GPU image. A-Eye and digiKam are no longer pipeline steps (digiKam stays an optional tool) | Built (0.14.0) - see [Step 5](stages/step5.md) |
| 6 | Stages 11-12 (snapshot, PhotoPrism + Immich), better-copy swap, PhotoPrism export and restore | Planned |
| 7 | Re-processing the existing library end to end | Planned |

**0.15.1** - Tools > Re-check recommendations: today's duplicate keeper run again on every waiting Duplicate, Crop
and Group card, so cards made before 0.14.1 / 0.15.0 recommend the copy today's rule keeps, with the reason on the
card (`cur8 phase3 recheck-keepers`). Choices already made are never changed.

**0.15.0** - Photos turned upright at the start of Step 3 (sure ones automatically, unsure ones a Turn upright?
card) and Tools > Turn upright by folder or name (#33). Stacks: photos you kept together are linked, carry
`stack/S000123`, and have their own Review > Stacks view; `cur8 stacks backfill` builds them from earlier decisions
(#34). Every Review card and the Conflicts tab in the Groups look (#32). The Ollama re-check only says which pictures
are the same photo - which copy to keep comes from the duplicate keeper - and notes sideways copies (#30). People tab:
click a face to see the whole photo with that face outlined (#29).

**0.14.3** - Conflicts tab: Process's message no longer lists the waiting pages (they show when the list is
refreshed); place sections are titled "Place guess"; Process and Apply keep their **?** beside them.

**0.14.2** - Step 5: the face check no longer crashes when two faces in the enhanced picture overlap one face
equally, and any unexpected error in one photo is recorded against that photo while the run carries on.

**0.14.1** - Step 5 fixes: stops at the start with a clear message when cur8-enhance or Ollama is needed but not set
up or answering (#15); an empty Ollama answer is an error for that photo, not "described" (#17); a final write with
nothing to change is done (#18); cur8-enhance runs every model in full precision (#20); one photo's service error
never stops the run, and Ollama's answers are capped and retried once (#21); Step 5 feeds the Whole job bar (#22);
Tools > Redo Step 5 for chosen batches (#16). Remove duplicates exports ScanSplitter pages you approved before it
takes a duplicate PDF's pages out (#19). Conflicts: one card per photo with a section per field; Process does the
decided photos only, one write each (#23). Review cards: equal tiles with Keep | Merge | Move and a result band
(#24). Duplicate keeper: the most viewable picture with plain borders trimmed, a smaller copy only when clearly
better quality and as sharp, DPI ignored - Step 3 now needs cur8-enhance (#25).

**0.14.0** - Step 5 (#11): see [Step 5](stages/step5.md); one GPU job at a time across Cur8 (Steps 3, 4 and 5 take
the GPU turn); new `cur8-enhance` image. Move to on every review card (#10): one-picture cards get a Move to list;
cards with several photos (pairs, groups, Conflicts) get a list per photo and **Move all** - a photo moved this way
isn't a duplicate, nothing is merged from it (on a Conflicts card a merged copy comes back first). Tools > Files by
name: Send to ScanSplitter (#12) and Move files (#13).

**0.13.0** - Review cards by type (a button per type with its count), each with its own Process that does the
chosen cards and leaves the rest waiting; screenshot rules (Ollama must agree unless a screenshot name or folder
says so; a system-bar question; scans are never screenshots; tall pictures padded, not squashed; better image-model
descriptions; screen size only supports); Tools: re-check waiting Review cards with Ollama (recommendations only,
recorded for a better model later) and Review set-aside camera photos; A-Eye dropped from the roadmap.

**0.12.2** - the Review cards list really is quick now: the hide-duplicates check was one query that re-read every
waiting card for each duplicate card (13,000 cards: about a minute per call); it is now two plain reads (0.02 s).

**0.12.1** - the Review cards list is quick again: the hide-duplicates check ran once per card, so 13,000
waiting cards took many minutes and the sub-tab stayed empty; and pages no longer wait while a job is writing - the
database setup that wrote on every page request now runs once per process.

**0.12.0** - the Conflicts tab draws its cards again, and a test runs the page's script so a page error fails the
build (#4); one Review tab with Plan review, Conflicts and Review cards sub-tabs (#2); Sources and Notifications
cards moved into their Settings sub-tabs (#3); Step 4 Enrich default country - primary and secondary country, the
start point to disprove (80 % to move a photo out of it), unplaced photos get the country and a pin at its centre
tagged `location/assumed` (#5).

**0.11.0** - renamed **Cur8** (was ImagePipe; repo [cur8-ai/pipeline](https://github.com/cur8-ai/pipeline), images
`ghcr.io/cur8-ai/cur8` and `ghcr.io/cur8-ai/cur8-ml`, command `cur8`, config `/config/cur8.yml`, `CUR8_FILESTACK`;
the old names are still read) (#143). Run tab redesigned, new Tools tab, Reports renamed Logs (#144); Fingerprinting
dry run (#145); finished one-off tools removed (#146); Resize boxes to the current setting (#142); Not the same photo
per copy (#135); Status tab and saved status report (#141); every build gets its own version number (#147).
