# Web UI

`cur8 serve` runs a small web page for settings, running jobs and reading
reports. It is built into the image - no extra container.

```
http://<host>:8020/
```

There is **no login**: keep it on your LAN.

## Pages

| Page | What it does |
|---|---|
| Run | The running job at the top - a whole-job progress bar, done / total, rate, elapsed, ETA and what it is doing now, with **Pause** and **Stop** - and a 150 px log (whole-job lines hidden; the big log is on the Logs tab). Below, the four steps in process order: **Step 1 Triage**, **Step 2 Fingerprinting** (phase 2), **Step 3 Cleanup** (phase 3), **Step 4 Enrich** (phase 4). Each shows how many are ready (big number), its fields, and one Run button with a **Dry run** tick box, on by default: the button says **Dry run**, or **Moves files** (Enrich: **Writes into photos**) in orange when unticked. While a job runs every Run button waits (one job at a time). (#144) |
| Tools | (0.14.0) **Files by name**: paste names (current file name, ID or original name), **Find** shows where each is now (in the flow or in sorted/) and what it waits on; **Send to ScanSplitter** sends them to a new project "Cur8 manual <date time>" (no dry run; handled like album pages, #12); **Move files** moves each (its own Move to list, or **Move all**) after an OK - files in the flow leave it and their waiting cards close (#13). **Step 5 tools**: Enhance test, A-Eye scan, **Redo Step 5** for chosen batches (0.14.1, #16 - see [Step 5](stages/step5.md#redo-step-5-0141-16)). **Turn upright** (0.15.0, #33): a folder or names, Look, then Turn the ones ticked - see [Phase 3](stages/phase3.md#turn-upright-0150-33). (0.11.0) One-off and fix-up jobs, each with what it does in plain words, a **When:** line and its own **Dry run** tick box where it has one: **Catalogue (inventory)** and **PhotoPrism export**; Triage tools (Duplicates, Check PDFs, Redo a ScanSplitter project, Export list of files); Fingerprinting tools (Ready check); Cleanup tools (Re-check waiting Review cards with Ollama, Review set-aside camera photos, Fetch split photos, Resize boxes to the current setting, ScanSplitter clean-up); Enrich tools (Location guessing test). The running job shows at the top here too. (#144) |
| Status | Every step - processed, ready, in progress, waiting on you, errors, last run, time left; click a step for where its files ended up (total and since the last saved report) and its top error reasons - the services (up or down, files done, errors, confidence spread, how often you agreed), file types and free space. **Save report** writes `status-<time>.md` and `.csv` under `reports/status/` (Logs tab). The same as `cur8 status` (`--save` saves it). (#141) |
| Files | Search the files triage has placed and move them to another triage destination - see [Moving files by hand](stages/triage.md#moving-files-by-hand-files-tab) |
| Review | (0.12.0, #2: one tab with three sub-tabs; the waiting-conflicts count shows on **Review** and on **Conflicts**.) **Plan review**: every file the last triage plan placed - from, to, bucket, rule, date and smartname and where each came from - filterable by bucket and rule, and searchable; nothing here has moved yet. **Conflicts**: dates/times (time zone included) and locations that disagree, and photos whose ID couldn't be written - see [Conflicts](#conflicts). **Review cards**: Step 3 Cleanup's calls that need you, one type at a time (0.13.0: a button per type with its count - Duplicates, Crops, Groups, Screenshots, Memes/graphics, Documents, Uncertain, Album pages, Small photos, Set-aside camera photos, PDFs); choose, then **Process [type]**, which does the cards of that type that have a choice and leaves the rest waiting - and the last dry run's list (read-only, each marked automatic or review) - see [Phase 3](stages/phase3.md#dry-run-and-review). Choices are saved when you change sub-tab. (0.15.0, #32) Every card type uses the same look: a status chip by the title, equal tiles with a coloured result band, the choices as joined buttons, an action row (Use recommended, Clear, plus Move to / Corrupt where the type has them) and a facts line. One-picture cards have their type's choices under the picture (album pages and PDFs: **Split | Document | Ignore | Corrupt**); Enhancement shows original and enhanced, each **Keep | Drop**; **Turn upright?** shows the photo four ways round with **This way up**. **Stacks** (0.15.0, #34) is a sub-tab of its own - see [Phase 3](stages/phase3.md). (0.14.1, #24) Duplicate, crop and group cards show every picture as an equal tile with **Keep | Merge | Move**: Keep stays, Merge puts its details into the first kept picture and moves it to the place in **Merged pictures go to** (right of the action row; 08-size-dup by default), Move sends it on its own to the list that appears under it. A coloured band on each picture says what will happen (KEEP, MERGED into Image n, MOVES to ...). Action row: **Use recommended**, **Keep all**, **Move all**, **Clear** (pairs also **Image 1 is corrupt**). A chip by the title says *waiting for you*, *decided* or *keep at least one to merge into*; a facts line under the tiles gives the scores and why the recommended copy was chosen |
| People | (0.14.0, #11) Faces Step 5 couldn't name for sure. **Unknown faces**: look-alike faces as one group card - Name (type or pick), Ignore face, Leave unnamed for the whole group; Remove on a face that isn't one of them. **Is this ...?**: Yes / No / Someone else. **People**: everyone named, with Rename (to an existing name merges the two), Families and their faces (Not them on a wrong one). Each face card can move the whole photo (Move to, done by the next Step 5 run). Click a face to see the whole photo with that face outlined (0.15.0, #29). Choices are saved straight away; they reach the files with the next Step 5 run - see [Step 5](stages/step5.md) |
| Actions | Everything triage has done, newest first, filterable and searchable (the same as `actions.csv`) |
| Logs | (Was Reports.) The live log of the running job, 480 px, with **Hide whole-job lines**; **Recent jobs** (the last 25); then every report and log, to read in the page or download, and the JPEG/PNG working copies from `cur8 layered render`. **Delete** next to each removes that file; **Delete all logs** removes every log and report listed (asks first; refused while a job runs). |
| Settings | Every setting in the config file, as a form (one sub-tab per section) or as raw YAML. **Catalogue** starts with the **Sources** list, each with **Inventory this source** (opens the Tools tab with that source chosen); **Notifications** starts with **Send test notification** (0.12.0, #3). Triage shows the filestack folder read-only (it comes from `CUR8_FILESTACK` in the compose file) and the **Categories** list: each category's extensions and the pipeline that picks it up, or none. **External tools**: the address (and login or API key) of ScanSplitter, PhotoPrism, Immich, A-Eye, digiKam, cur8-ml and Ollama, each with a **Test** button. The Run tab shows under each step's title what's ready for it (0.10.1, #139), and the
Files tab also finds files inside Cur8's flow - processing, excluded, later the library - with where each is,
its stage and what it waits on (shown, not moved; #136). (ScanSplitter also has **Delete finished ImagePipe projects** and **Wait after the last fetch (days)** - see [Triage](stages/triage.md#check-pdfs)). **Endpoints**: tick **Show in the Review tab's Move to list** for each endpoint (sorted category, excluded or quarantine folder) the Move to lists should offer (every Review card and Conflicts card from 0.14.0, #10 - one-picture cards have a Move to list; cards with several photos have a list under each photo, *move on its own*, and **Move all**; a photo moved this way isn't a duplicate and nothing is merged from it; Tools > Move files and the People tab use the same list); until you tick *use this section* the default list is used |

**Apply asks first.** It is the one job that moves files, so the page shows how
many files are planned and asks you to confirm.

**Stop** is the same as Ctrl+C in a terminal: the job stops cleanly and keeps
everything it has done; running it again carries on.

**Saving settings** checks every value with the same checks the command line
uses, and only saves if they pass. The previous file is kept beside it as
`cur8.yml.bak-<date>-<time>`. The form writes a clean file, so comments are
not kept; the Raw YAML view saves exactly what you type. Changes apply to the
next job you run.

## How jobs run

Each job is a separate `cur8 ...` process, exactly as if you typed the
command - the page only starts it and shows its output. Each finished job's
output is also saved as `ui-job-<time>.log` in the log folder.

If the container is stopped while a job is running, the job is stopped the
same way as the Stop button. Triage apply finishes off any half-done move on its
next run.

## Setting it up

In the compose file:

- `command: ["serve"]` and `restart: unless-stopped`, so the page stays up
- a port, e.g. `8020:8020` (change the left-hand number to use another host port)
- the config folder mounted **read-write**, so Settings can save

`cur8 serve --port N` changes the port inside the container;
`--host` the address it listens on (default: all).

## Pausing a job

**Pause** freezes the running job where it is - the job and all its worker
processes (and exiftool) stop using CPU and disk - and **Resume** carries on
from exactly the same point. Time spent paused doesn't count in the elapsed
time or the ETA. Nothing is lost, but a paused job still holds its place: no
other job can start until it is resumed or stopped. **Stop** works on a paused
job too (it resumes it just long enough to stop cleanly).

A pause lasts only while the container runs. If the container is restarted
while a job is paused, the job ends as if stopped; scan and apply carry on from
where they were next time, and plan starts over (keeping every ID it gave).

## External tools

Settings -> **External tools** holds where each outside tool is: ScanSplitter,
PhotoPrism (address, username, password), Immich (address, API key), A-Eye
(address, username, password), digiKam (address, username, password), cur8-ml
(address) and Ollama (address, model). Nothing is hard-coded, so the same image works on any system.
Apprise stays under **Notifications** and is tested with the Run tab's
"Send a test notification".

**Test** checks the tool from inside the Cur8 container with what is in the
form (saved or not) and changes nothing in the tool:

| Tool | Test |
|---|---|
| ScanSplitter | `GET /api/health` answers `ok` |
| PhotoPrism | `GET /api/v1/status` answers `operational`; with a username and password, signs in and out again |
| Immich | `GET /api/server/ping` answers `pong`; with an API key, `GET /api/users/me` accepts it |
| A-Eye | `GET /api/health` answers; with a username and password, signs in to `GET /api/watch/status` (HTTP Basic, read-only) |
| cur8-ml | `GET /health` answers; shows the model, the GPU and its free memory |
| Ollama | `GET /api/tags` answers; with a model set, checks it is pulled there |
| digiKam | the web page answers; with a username and password, signs in (HTTP Basic). Without them a page that asks for a login fails the Test |

HTTPS addresses with self-signed certificates are accepted. Passwords and keys
are saved in `cur8.yml` in plain text.

A container on Docker's host network can't reach containers on a macvlan
network of the same host (and the reverse) - a Test that times out may mean
that, not a wrong address.

## Conflicts

Phase 2 never writes a date or location that disagrees with another source for
the same photo. Each photo with disagreements is **one card** in the **Conflicts** tab (0.14.1, #23), with a
**section** per field - Write failed, Date / time, Location, Place guess - each with its own options and *similar*
tick box. The card's chip says *decided* when every section has a choice (else *n of m chosen*). From 0.15.0 (#32)
each copy is a tile - the kept copy **Stays | Move**, a merged copy **Stays merged | Not the same | Move** - with a band
saying what will happen (the kept copy's shows what Process will write), and each section's values are one row of
joined buttons, the recommended one tinted and ticked. Each section shows:

- a thumbnail of the kept copy (and of the other copies, for duplicates)
- each value with where it came from: the photo's EXIF, another copy, or the
  Google Takeout `.json`
- a **recommended** value with the reason, where there is one. For a date that
  is the same moment written once in local time and once in UTC, it keeps the
  local time and adds the time zone. For a location it is the value most photos
  from the same camera within an hour agree with, with a confidence %; it is
  never applied by itself (an image-based estimate comes with stage 8)
- **Use this** next to each value, each with a **?** saying what it does, and
  **give all similar conflicts the same choice** - similar means the same field,
  the same kinds of source and, for dates, the same difference (for example
  "camera time vs Takeout time, +10:00")
- click a picture to see it about three times bigger (copies side by side); click
  or press Esc to close

**Choosing and processing (0.9.6).** Clicking **Use this** / **Do this** only
chooses it (click again to clear). Previous, Next, the Page list, the filters and
leaving the tab save the page's choices. Filters: kind, **batch** (each with *N/M
decided*) and **undecided only**; **Go to next undecided** jumps to the next page
with a card still to choose. **Process** (0.14.1, #23; was *Process batch*) does only the photos whose card is
fully decided, in the batch and kind filtered; nothing is refused. The message says how many were started and how
many stay waiting; they show when the list is refreshed. Each photo's chosen date, location and place are written in **one** write,
with the same safe write as stage 2 (a copy is written and checked, then swapped in; RAW files get their sidecar);
moves, *Not the same photo* and write failures are done first. Cards made before 0.14.1 (one per field) show
together on the photo's card, keeping their choices. The photo waits
as `pending-conflict` until every conflict for it is resolved; the run carries on
with the other photos meanwhile. One that can't be done keeps its choice and is
listed in `<reports_dir>/decisions/process-conflicts-<batch>-<time>.csv`.

**Not the same photo - keep both (0.9.8, #116):** on a date or location conflict where
the other copy was merged in as a *similar* duplicate (it is in `08-size-dup`). When
processed, that photo comes back into its batch as a photo of its own; the keywords,
captions, faces and rating it added to this photo are taken off again (merges made
before 0.9.8 weren't recorded, so for those they stay - the report says so); the
conflict closes, and the two are never matched again.

**Not the same photo, per copy (0.11.0, #135):** when a card shows the kept photo and several
merged copies, each copy merged as a similar photo has its own **Not the same photo** tick box
under its picture. Tick any number: only those copies come back as photos of their own (what each
added is taken off; each pair is never matched again), and their values leave the card. Copies not
ticked stay merged. Ticked copies, and their rows, are highlighted. A value from a ticked copy can't
be chosen. Ticks alone count as a decision: when processed, the card closes if only one value is
left (the kept photo's own), otherwise it waits, with a note, for a choice from what is left. The
Process report lists each copy brought back. **Keep both** still brings back every copy.

**Every conflict on the page at once (0.9.7, #105):** the bar's list gives every
conflict on the page that has no choice yet the **recommended value**, or one source
or write-failed option, where that conflict has it. Conflicts already chosen are left
alone; any can still be changed before **Process**.

**Write failed** cards (filter: *write failed*) are photos whose ID couldn't be
written. Each shows why and exiftool's message, and the options **Exclude**,
**Mark corrupt**, **Convert to PNG and continue** (BMP, TIFF, single-frame GIF),
**Use an .xmp sidecar and continue** and **Retry**, each with **Do this**.
"Similar" means the same file type and cause. See
[Phase 2](stages/phase2.md#write-failures).

The **Review** tab (phase 3) works the same way - see
[Phase 3](stages/phase3.md#dry-run-and-review).

Something not working - for example *Failed to fetch* after an update? See
[Troubleshooting](troubleshooting.md).
