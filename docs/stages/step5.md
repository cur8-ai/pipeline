# Step 5: enhance, describe, faces

Built in 0.14.0 (#11, decided 7-8 Dec 2026). It replaces the old plan for phase 5 (A-Eye and a digiKam pause):
A-Eye isn't used, and digiKam is no longer part of the pipeline (it stays an optional tool).

```
cur8 step5 run [--batch B | --count N | --all]
cur8 step5 enhance-test [--count 200]
cur8 step5 aeye-scan [--count 500]
cur8 step5 status
```

Web UI: Run tab > Step 5 (one button, it writes into the photos - the Enhance test is the way to see what
enhancement would do first), Tools tab > Step 5 tools, the People tab, and two Review card types (Enhancement,
Blurry/accidental). Settings > Step 5. Needs **cur8-enhance** and Ollama (Settings > External tools).

## What happens, in order

Batch by batch (batches Step 4 has finished), one part at a time over the whole batch. **One GPU job at a time
across Cur8**: Step 3, Step 4 and each GPU part of Step 5 take the GPU turn (a lock file beside the manifest); a job
that wants the GPU while another holds it waits and shows `[waiting for GPU]` with who holds it. Each GPU part loads
its model, runs the batch, then unloads (Ollama is told `keep_alive: 0`). Before each part the GPU must have
`min_free_gpu_mb` free; if something outside Cur8 holds it, Step 5 waits and retries (a line every minute) up to
`service_wait_minutes`. There is no time-of-day schedule.

**Before anything (0.14.1, #15):** with enhancement or faces switched on, cur8-enhance must be set up (Settings >
External tools > cur8-enhance) and answering; with AI description on, Ollama must be. If not, Step 5 stops at once
with a message saying which and where to set it - no batch is touched or marked done. The **Whole job** bar on the
Run tab shows Step 5's progress and ETA across every batch of the run (#22).

1. **Partial-corruption check** (no GPU). How much of the picture is damaged: the file ends early, grey bands,
   repeated rows or a colour-smeared lower part. Plain even areas of a real photo (sky, a wall, black night) aren't
   counted. More than `corrupt_pct` (50 %) -> moved to `sorted/excluded/10-corrupt` (reason
   `quality/corrupt-partial`), no card. Less: nothing happens.
2. **Enhance** (cur8-enhance): auto-levels and white balance, sharpening, then AI restore - Real-ESRGAN for
   detail and GFPGAN for faces - and 2x larger only when the long edge is under `upscale_below_px` (2,000 px).
   Photos scoring `skip_restore_score` (70) or more skip the AI restore: auto-levels only, kept only if it scores
   higher. JPEG and PNG are enhanced; other formats are left as they are.
3. **Score**: quality without a reference = the average of MUSIQ and TOPIQ, 0-100. Faces: ArcFace cosine similarity
   of each face in the original and the enhanced picture (a face that can't be found again counts 0).
   - faces at `face_same` (0.80) or more = unchanged; below `face_changed` (0.60) = changed; between = viewer
   - score up `keep_gain_pct` (10 %) or more and faces unchanged (or no faces) -> enhanced kept automatically
   - no gain, or faces changed -> enhanced discarded automatically
   - anything else -> the viewer (Review tab > Enhancement): both pictures, both scores, the recommendation;
     Keep enhanced / Keep original / Keep both / Corrupt / Move to
   - **Manual check of every enhancement** (tick box, off by default): nothing is decided automatically; every
     photo goes to the viewer with the recommended choice preselected (the page's Apply "recommended" fills them).
4. **The chosen image**: keeping the enhanced picture puts a checked copy of it, carrying the original's metadata
   (Orientation 1 - it is already upright), in the original's place under the same name and ID; the original moves
   to `sorted/excluded/16-enhance-not-chosen`. Keeping the original deletes the enhanced copy (Cur8's own temporary
   file in `<filestack>/imagepipe/enhance/<batch>/`). Keep both: the enhanced picture becomes a photo of its own
   with a new ID, recorded as a different photo from the original.
5. **AI description and tags** (Ollama, the model set in External tools - qwen3-vl:8b-instruct on amd9): one or two
   English sentences and up to `max_keywords` (10) tags, lowercase and singular. The same answer says whether the
   picture is a document and whether it looks accidental. The answer is capped in length and repeats are penalised
   so the model can't loop (0.14.1, #21). An empty answer or an error from Ollama about one photo is asked once more;
   still nothing -> an error recorded against that photo (it isn't marked described, the run carries on, and the next
   run or Redo asks again, #17). Only Ollama itself being unreachable stops the run. From 0.14.2 the same holds for
   any unexpected error in any part of Step 5: it is recorded against that photo (Logs tab report, and `note` in
   `p5_files`) and the run carries on.
   - **Final document check**: the model says document and the words read agree (Step 3's `ocr_words` rule) ->
     keyword `document/possible`, moved to `sorted/quarantine/document-possible`, no card.
   - **Blurry**: the score after enhancement (or the original's, if kept) below `blurry_score` (30) -> keyword
     `quality/blurry`. **Accidental**: below `accidental_score` (20) and the model says accidental ->
     `quality/accidental`. Both get a Review card (Blurry/accidental): Keep / Corrupt / Move to; the photo waits.
6. **Faces** (cur8-enhance finds and fingerprints them; Cur8 matches): Cur8 learns from the named faces already in
   the files - PhotoPrism's (written by the export) and any digiKam names - and from every name you give or confirm.
   - at `face_auto` (0.68) or more alike to someone -> auto-tagged
   - from `face_suggest` (0.50) up -> an "Is this ...?" card (Yes / No / Someone else)
   - anything else -> grouped with look-alike faces (`face_group`, 0.55) on the People tab
   - every face that isn't auto-tagged gets a state there: **Name**, **Ignore face** (the area isn't written and it
     isn't suggested again) or **Leave unnamed** (the area is written without a name, to name later)
   - group cards act on every face in the group; **Remove** takes one face out when the match is wrong - it goes
     back on its own or to a better group and is never grouped with those faces again. "No" never suggests that
     person for that face again.
   - each face card can also move the whole photo (Move to), done by the next Step 5 run
   - a photo waits until every face in it has a state; the rest of the batch carries on
7. **Final write** - once nothing waits for the photo, one checked write (`safe_write`):
   - caption: `<your caption> | AI: <description> | People: <names>` (no caption of yours: `AI: ...`). Names are the
     named and auto-tagged faces, left to right; nothing added if none. A re-run replaces only Cur8's own parts.
   - keywords: the AI tags, `ai/described`, `quality/...` and the family keywords; Cur8 records what it added, so a
     re-run takes off only its own and never your keywords
   - face areas (MWG regions): named and auto-tagged with the name, unnamed without, ignored left out
   - `People|<Name>` (Lightroom) / `People/<Name>` (digiKam) tags, and `Families|<Family>` / `Families/<Family>`
     plus the flat family keyword

## A-Eye text

The **A-Eye scan** (Tools tab, read-only) lists the descriptions and keywords already inside a sample of photos,
grouped by pattern with examples. You tell Cur8 which are A-Eye's in Settings > Step 5 (A-Eye descriptions: regular
expressions; A-Eye keywords: wildcards). A caption matching one is replaced by Cur8's description (the old text is
kept in the manifest, `p5_files.aeye_old`, not in the file) and matching keywords are taken out. Your own captions
and keywords, and the PhotoPrism album/favourite keywords, are never touched.

## Families

Set per person on the People tab (People view > families, comma between; picked from the families already used, so
the spelling stays the same). A photo gets the family keywords of **everyone** in it, so one search for a family
finds every photo with any member of it, whoever else is in the shot. The file format keeps only a name on a face
area, so family keywords are on the photo. Changing someone's families updates their photos still in Cur8 at the
next run; photos already in the library are part of Step 6 (not designed yet).

## Redo Step 5 (0.14.1, #16)

Tools tab > **Redo Step 5**: runs Step 5 again for batches it has already finished, so their photos get the parts
they missed - for example batches that ran while cur8-enhance wasn't set up. Type batch names in the box (wildcards,
comma between: `1997-*, pp-2003-*`); **Only batches missing enhancement or faces** is ticked by default. The list
shows each finished batch with photos, Enhanced, Described, Faces and Final write (with failures); batches with no
photos left aren't listed. Every row is ticked; untick any to leave it out. **Redo all shown (n)** asks OK/Cancel and
runs as a job. A photo already enhanced isn't enhanced again, names already given are kept, photos whose description
was empty are asked again, and every photo gets its final write again (a write with nothing to change counts as
done, #18). Command line: `cur8 step5 redo --batch NAME` (repeatable) or `cur8 step5 redo --missing`.

## The Enhance test

Tools tab > Enhance test: `test_count` (200) random photos through enhancement, scoring and the face check with the
settings as they are. Nothing in the flow changes. The report (Logs tab, `reports/step5/enhance-test-<time>/`)
counts would-be kept / discarded / viewer, with `-original.jpg` / `-enhanced.jpg` samples to look at.

## cur8-enhance

The GPU helper image `ghcr.io/cur8-ai/cur8-enhance:latest` (built from `enhance/` on every merge to main).
Deployment decided 7 Dec 2026: in the cur8 compose file beside cur8 and cur8-ml, `network_mode: host`, port 8040,
models in `/appdata/cur8/enhance` mounted at `/models`, user 1000:1000, NVIDIA GPU reservation; Settings > External
tools > cur8-enhance = `http://127.0.0.1:8040`. Models download on first use: Real-ESRGAN x2plus, GFPGAN 1.4,
pyiqa's MUSIQ and TOPIQ, InsightFace buffalo_l (RetinaFace + ArcFace). Every model runs in full precision (fp32)
from 0.14.1 (#20): GFPGAN can't run in half precision, and one setting for all keeps results the same everywhere.
Step 3 also uses its quality score to choose which duplicate to keep, so it must be running for Step 3 (0.14.1, #25).

Not included: "Bringing Old Photos Back to Life" (scratches and fading on scans) - it has no maintained package; the
restore uses Real-ESRGAN and GFPGAN only.

## Records

Manifest tables `p5_batches`, `p5_files` (scores, decisions, the AI text, what Cur8 added), `p5_faces`, `p5_people`,
`p5_families`, `p5_person_families`, `p5_face_no`, `p5_face_apart`, `p5_moves`. Reports: `reports/step5/`.
