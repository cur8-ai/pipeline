"""Description of every config setting, used to draw the settings form.

Each field: key, type, label, help, and for some: choices, default.
Types: str, path, int, bool, choice, multi (several choices), list (lines of
text), size (e.g. 20MB), map (key -> choice), sources (list of records),
group (fixed sub-mapping; with "test" a Test button checks that tool), secret
(a password or key: typed in a hidden field), readonly (shown, never saved: comes from the compose
file), categories (name -> pipeline + extensions).
"""

from __future__ import annotations

from imagepipe.phase4.countries import labels as country_labels
from imagepipe.triage.config import EMBED_KINDS, FILESTACK_ENV, PIPELINES
from imagepipe.triage.kinds import DEFAULT_CATEGORIES

TOP = [
    {"key": "id_prefix", "type": "str", "label": "ID prefix", "default": "IP", "confirm": True,
     "help": "New pipeline IDs start with this (1 to 4 capital letters), then 16 characters that sort by time. "
             "Changing it only affects new IDs: existing IDs keep theirs and are still recognised"},
    {"key": "id_prefixes_earlier", "type": "list", "label": "Earlier ID prefixes (still recognised)", "optional": True,
     "help": "Kept automatically: when the ID prefix changes, the old one is added here"},
    {"key": "timezone", "type": "str", "label": "Time zone", "default": "Australia/Brisbane",
     "help": "Used for timestamps in the databases, logs and reports"},
    {"key": "manifest", "type": "path", "label": "Manifest database", "help": "Cur8's manifest (SQLite file)"},
    {"key": "log_dir", "type": "path", "label": "Log folder"},
    {"key": "reports_dir", "type": "path", "label": "Reports folder"},
]

CATALOGUE = [
    {"key": "sources", "type": "sources", "label": "Catalogue sources", "top": True,
     "help": "Folders the catalogue reads (read-only)",
     "fields": [
         {"key": "name", "type": "str", "label": "Name"},
         {"key": "path", "type": "path", "label": "Path"},
         {"key": "host_path", "type": "path", "label": "Host path (shown in reports)", "optional": True},
         {"key": "exclude", "type": "list", "label": "Exclude patterns", "optional": True},
     ]},
    {"key": "workers", "type": "int", "label": "Workers", "default": 8, "help": "Parallel readers"},
    {"key": "hash", "type": "choice", "label": "Hash", "choices": ["sha256", "none"], "default": "sha256"},
    {"key": "read_image_metadata", "type": "bool", "label": "Read image metadata", "default": True},
    {"key": "use_exiftool", "type": "bool", "label": "Use exiftool (RAW and video)", "default": True},
    {"key": "list_archive_contents", "type": "bool", "label": "List zip contents", "default": True},
    {"key": "batch_size", "type": "int", "label": "Files per database commit", "default": 500},
]

NOTIFY = [
    {"key": "apprise_url", "type": "str", "label": "Apprise URL", "default": "",
     "help": "Base URL of the Apprise API, e.g. http://10.10.1.32:8001"},
    {"key": "apprise_key", "type": "str", "label": "Apprise config key", "default": ""},
    {"key": "tags", "type": "str", "label": "Apprise tags", "default": ""},
    {"key": "events", "type": "multi", "label": "Notify on", "choices": ["finished", "error"],
     "default": ["finished", "error"]},
]

TRIAGE = [
    {"key": "database", "type": "path", "label": "Triage database"},
    {"key": "log_dir", "type": "path", "label": "Log folder"},
    {"key": "reports_dir", "type": "path", "label": "Reports folder", "help": "Plan reports and actions.csv"},
    {"key": "filestack", "type": "readonly", "label": "Filestack folder", "env": FILESTACK_ENV,
     "help": f"Set by {FILESTACK_ENV} in the compose file and can only be changed there. Everything triage "
             "sorts goes to <filestack>/sorted/; archives are extracted in <filestack>/triage/work/. It must be "
             "inside the same container mount as the triage sources, or every move becomes a copy."},
    {"key": "sources", "type": "sources", "label": "Triage sources", "help": "Files are MOVED out of these",
     "fields": [
         {"key": "name", "type": "str", "label": "Name"},
         {"key": "path", "type": "path", "label": "Path"},
         {"key": "exclude", "type": "list", "label": "Exclude patterns", "optional": True},
     ]},
    {"key": "categories", "type": "categories", "label": "Triage Categories", "choices": list(PIPELINES),
     "default": DEFAULT_CATEGORIES,
     "help": "Each category is a folder under <filestack>/sorted/. Extensions decide the category (content "
             "checks for empty, corrupt or encrypted files come first). Pipeline: which pipeline picks the "
             "category up, or none (the folder is the files' final place). One pipeline per category."},
    {"key": "workers", "type": "int", "label": "Workers", "default": 8},
    {"key": "verify", "type": "choice", "label": "Verify moves", "choices": ["auto", "hash"], "default": "auto",
     "help": "auto: inode check for same-disk moves, SHA-256 for copies. hash: SHA-256 always"},
    {"key": "embed_metadata", "type": "multi", "label": "Write ID into files", "choices": list(EMBED_KINDS),
     "default": [], "help": "Off by default - Cur8 stage 2 writes the ID"},
    {"key": "reverse_geocode", "type": "bool", "label": "GPS to place names", "default": True},
    {"key": "day_first", "type": "bool", "label": "Day first in dates (03-04 = 3 April)", "default": True},
    {"key": "live_photo_max_bytes", "type": "size", "label": "Largest Live Photo clip", "default": "20MB"},
    {"key": "max_archive_depth", "type": "int", "label": "Archives inside archives, depth", "default": 5},
    {"key": "max_extract_bytes", "type": "size", "label": "Largest unpacked archive", "default": "200GB"},
    {"key": "smartname_max_length", "type": "int", "label": "Smartname length", "default": 80},
    {"key": "dedupe_skip_categories", "type": "list", "label": "Duplicates: categories not checked",
     "default": ["web-pages", "code", "software"],
     "help": "Remove duplicates leaves these triage categories alone (files that only work together with the "
             "files around them: saved web pages, code, installed software)"},
    {"key": "dedupe_backup_words", "type": "list", "label": "Duplicates: backup / temporary folder words",
     "help": "A folder whose name contains one of these words lowers that copy's chance of being kept (-2). "
             "Whole words: PhotoTemp counts as Photo + Temp, so 'temp' matches; 'Golden Bay' doesn't match 'old'"},
    {"key": "dedupe_ignore_words", "type": "list", "label": "Duplicates: ignore words (score 0)",
     "help": "Folder names that neither help nor hurt a copy's chance of being kept, e.g. onedrive*, USBDrive*, "
             "SPDrive*. * matches any characters; the whole folder name must match. Checked before the backup words"},
    {"key": "dedupe_case_insensitive", "type": "bool", "label": "Duplicates: ignore upper/lower case in words",
     "default": True, "help": "On: 'backup' matches Backup and BACKUP. Off: words match only as written"},
    {"key": "pdf_text_words", "type": "int", "label": "PDF check: words that make a document", "default": 7,
     "help": "Triage: check PDFs. A PDF with any page holding more words than this (text layer, or OCR when the "
             "text layer has fewer) is a document and never goes to ScanSplitter. A word is 2 or more letters/digits"},
]

TOOLS = [
    {"key": "scansplitter", "type": "group", "label": "ScanSplitter", "test": True,
     "help": "Splits PDF photo pages (triage: Check PDFs) and album pages chosen for ScanSplitter on the Review tab "
             "into photos. Test calls /api/health. Every project Cur8 makes gets the settings below; projects it "
             "already made get them before it exports from them",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:8010"},
                {"key": "detection_mode", "type": "choice", "label": "Detection mode", "default": "scansplitterv7",
                 "choices": ["scansplitterv7", "scansplitterv5", "scansplitterv4", "scansplitterv3", "album-splitter",
                             "openrouter"]},
                {"key": "album_layout", "type": "choice", "label": "Album layout", "default": "auto",
                 "choices": ["auto", "single", "spread"]},
                {"key": "min_area", "type": "int", "label": "Smallest photo (% of page)", "default": 2},
                {"key": "max_area", "type": "int", "label": "Largest photo (% of page)", "default": 100},
                {"key": "auto_rotate", "type": "bool", "label": "Auto-rotate", "default": True},
                {"key": "edge_cleanup", "type": "choice", "label": "Edge cleanup", "default": "tight",
                 "choices": ["off", "conservative", "tight"]},
                {"key": "auto_deskew", "type": "bool", "label": "Auto-deskew", "default": True},
                {"key": "restore_color", "type": "bool", "label": "Restore colour", "default": True},
                {"key": "upscale_2x", "type": "bool", "label": "2x upscale", "default": True},
                {"key": "format", "type": "choice", "label": "Photo format", "default": "jpeg",
                 "choices": ["jpeg", "png"]},
                {"key": "quality", "type": "int", "label": "JPEG quality", "default": 100},
                {"key": "include_gps", "type": "bool", "label": "Include GPS", "default": False},
                {"key": "max_pdfs_per_project", "type": "int", "label": "Most PDFs per project", "default": 200},
                {"key": "approval", "type": "choice", "label": "Approval", "default": "auto",
                 "choices": ["auto", "review", "project"],
                 "help": "auto: pages ScanSplitter raised no CHECK flag for are approved and exported straight away; "
                         "review: every page waits for you to approve it in ScanSplitter; project: every page waits "
                         "for you, and nothing from a project is exported until every page in it is approved"},
                {"key": "delete_finished", "type": "bool", "label": "Delete finished ImagePipe projects", "default": True,
                 "help": "Deletes a project Cur8 made (album pages, Check PDFs) once every page in it is approved, "
                         "every page has been fetched back into Cur8, no page is in error, and the wait below has "
                         "passed since the last fetch. Checked after Fetch split photos and Check PDFs, or with "
                         "Run tab > ScanSplitter clean-up. Only the ScanSplitter project goes; photos and records stay"},
                {"key": "delete_after_days", "type": "int", "label": "Wait after the last fetch (days)", "default": 30,
                 "help": "How long a finished project is kept after its last page was fetched, so pages approved "
                         "again in ScanSplitter and PDF Reprocess still work"}]},
    {"key": "photoprism", "type": "group", "label": "PhotoPrism", "test": True,
     "help": "Test calls /api/v1/status and, with a username and password, checks the login (signing out again)",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:2342"},
                {"key": "username", "type": "str", "label": "Username"},
                {"key": "password", "type": "secret", "label": "Password"}]},
    {"key": "immich", "type": "group", "label": "Immich", "test": True,
     "help": "Test calls /api/server/ping and, with an API key, checks the key",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:2283"},
                {"key": "api_key", "type": "secret", "label": "API key"}]},
    {"key": "a_eye", "type": "group", "label": "A-Eye", "test": True,
     "help": "Test calls /api/health and, with a username and password, signs in to /api/watch/status "
             "(reads only)",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:8000"},
                {"key": "username", "type": "str", "label": "Username"},
                {"key": "password", "type": "secret", "label": "Password"}]},
    {"key": "digikam", "type": "group", "label": "digiKam", "test": True,
     "help": "Test opens the web page, signing in with the username and password (HTTP Basic) if set",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "https://<host>:3011"},
                {"key": "username", "type": "str", "label": "Username"},
                {"key": "password", "type": "secret", "label": "Password"}]},
    {"key": "ml", "type": "group", "label": "cur8-ml (phase 3 GPU helper)", "test": True,
     "help": "SigLIP 2 image fingerprints and classification. Test shows the model, the GPU and its free memory",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:8030"}]},
    {"key": "enhance", "type": "group", "label": "cur8-enhance (Step 5 GPU helper)", "test": True,
     "help": "Enhancement, quality scores and faces for Step 5. Test shows the GPU and its free memory",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://127.0.0.1:8040"}]},
    {"key": "ollama", "type": "group", "label": "Ollama (vision model)", "test": True,
     "help": "Decides the photos the image model is unsure about. Can be on any server. Test checks the model "
             "is pulled there",
     "fields": [{"key": "url", "type": "str", "label": "Address", "placeholder": "http://<host>:11434"},
                {"key": "model", "type": "str", "label": "Model", "placeholder": "e.g. qwen2.5vl:7b"}]},
]

PHASE2 = [
    {"key": "enabled", "type": "bool", "label": "Phase 2 switched on", "default": False,
     "help": "Off until the PhotoPrism export exists. While off, Phase 2 jobs refuse to run"},
    {"key": "batch_size", "type": "int", "label": "Photos per batch", "default": 2000,
     "help": "A month with more photos than this is split; undated photos go in batches this big"},
    {"key": "burst_gap_seconds", "type": "int", "label": "Burst: seconds between shots", "default": 2,
     "help": "Photos from one camera this close together count as one burst (flagged only)"},
    {"key": "burst_min", "type": "int", "label": "Burst: at least this many photos", "default": 3},
    {"key": "low_res_pixels", "type": "int", "label": "Low resolution below (long edge, pixels)", "default": 1000,
     "help": "Flagged only; whether a bigger copy exists is checked at stage 6"},
    {"key": "file_name", "type": "str", "label": "File name", "default": "{id}", "preview": "file", "confirm": True,
     "help": "Phase 2 renames each kept photo to this (plus its extension); its Live Photo clip and RAW sidecar "
             "follow. Must start with {id}. Tokens: {id} {date} {time} {year} {month} {day} {original} {camera} "
             "{place}. A token with no value is left out. Changing it only affects photos renamed after the change"},
    {"key": "library_folders", "type": "str", "label": "Library folders", "default": "{year}/{year}-{month}",
     "preview": "folder", "confirm": True,
     "help": "Folders inside the library, used when photos move there (a later stage). Tokens: {year} {month} {day}; "
             "photos with no date go to 'undated'. Set it before the first photos reach the library: changing it "
             "later only affects photos moved after the change"},
]

PHASE4 = [
    {"key": "neighbour_hours", "type": "float", "label": "Time neighbours: within (hours)", "default": 2.0,
     "help": "A photo without GPS gets the location of same-camera photos taken this close in time"},
    {"key": "neighbour_km", "type": "float", "label": "Time neighbours: before and after within (km)", "default": 5.0,
     "help": "Applied automatically only when there's a GPS photo before AND after and they are this close to each "
             "other; otherwise it goes to the Conflicts tab"},
    {"key": "guess_confidence", "type": "float", "label": "Place guesses: review from (%)", "default": 60.0,
     "help": "GeoCLIP / Ollama guesses this sure or more go to the Conflicts tab as a place keyword; below: ignored"},
    {"key": "primary_country", "type": "choice", "label": "Primary country (where most photos were taken)",
     "choices": ["", *country_labels()], "labels": {"": "(none - off)", **country_labels()}, "default": "",
     "help": "Every place guess starts from this country and must be at least the out-of-country % to move a photo "
             "out of it. A photo nothing can place (scans too) gets this country as a keyword and a pin at its centre, "
             "tagged location/assumed - no Conflicts card"},
    {"key": "secondary_country", "type": "choice", "label": "Secondary country (the next hint)",
     "choices": ["", *country_labels()], "labels": {"": "(none)", **country_labels()}, "default": "",
     "help": "Ollama is told to consider this country next when a photo isn't from the primary country"},
    {"key": "out_of_country_confidence", "type": "float", "label": "Place guesses outside the primary country: from (%)",
     "default": 80.0, "help": "A guess that moves a photo out of the primary country needs this much; guesses inside "
                              "it use the review-from % above"},
    {"key": "own_photos", "type": "bool", "label": "Guess places from your own look-alike photos", "default": True,
     "help": "The most similar photos you have with a place suggest it; places you accept or reject teach it"},
    {"key": "geoclip", "type": "bool", "label": "GeoCLIP second opinion (limited to your places)", "default": True,
     "help": "GeoCLIP may only answer with the places of your own photos plus the towns of the primary and secondary "
             "countries (NZ/AU when none is set)"},
    {"key": "geoclip_scans", "type": "bool", "label": "Also guess places for scans and album photos",
     "default": False, "help": "Off until the GeoCLIP test shows it works on old prints"},
    {"key": "use_ollama", "type": "bool", "label": "Ask Ollama when GeoCLIP is unsure", "default": True},
    {"key": "digital_since", "type": "int", "label": "Digital-camera dates before this year are wrong",
     "default": 1990},
    {"key": "scan_dates_from", "type": "int", "label": "Scans: a scanner date from this year on is the scan date",
     "default": 1995, "help": "An earlier date on a scan was set on purpose: kept as a guess (date/possible) unless a "
                              "folder, album or caption year is found"},
]

PHASE3 = [
    {"key": "auto_similarity", "type": "int", "label": "Duplicates: automatic at or above (%)", "default": 97,
     "help": "Both checks (image model and perceptual hash) must reach this for a duplicate to be moved without asking"},
    {"key": "review_similarity", "type": "int", "label": "Duplicates: review from (%)", "default": 90,
     "help": "From here up to the automatic level, a possible duplicate goes to the Review tab; below it, photos are "
             "different. Crops always go to review"},
    {"key": "classify_auto", "type": "int", "label": "Not a photo: automatic at or above (% sure)", "default": 90,
     "help": "A screenshot/meme/document call this sure is applied without asking (never for photos with your work)"},
    {"key": "classify_review", "type": "int", "label": "Not a photo: unsure below (% sure)", "default": 60,
     "help": "Below this the image model is unsure: Ollama is asked (if set up), else it goes to review as uncertain"},
    {"key": "ocr_words", "type": "int", "label": "Words that make a document", "default": 20,
     "help": "Words read on an image (OCR) that support a 'document' call"},
    {"key": "min_free_gpu_mb", "type": "int", "label": "Free GPU memory needed (MB)", "default": 3000,
     "help": "Phase 3 won't start with less free memory on cur8-ml's GPU"},
    {"key": "use_ollama", "type": "bool", "label": "Ask Ollama about unsure images", "default": True},
    {"key": "service_wait_minutes", "type": "int", "label": "Ollama / cur8-ml down: wait up to (minutes)",
     "default": 60,
     "help": "If Ollama or cur8-ml stops answering during a run (for example while a backup restarts it), phase 3 "
             "waits and tries again every minute for up to this long, with a message to your phone, then carries on. "
             "Still down after that: the run stops cleanly and the next run carries on with the same batch"},
    {"key": "ollama_box_shrink_mm", "type": "float", "label": "Shrink Ollama's photo boxes by (mm, every side)",
     "default": 3.0,
     "help": "Ollama's boxes tend to take in the white border around each print. Every box it finds (album pages and "
             "Check PDFs) is made this much smaller on every side before it goes to ScanSplitter - worked out from the "
             "scan's DPI (PDFs: the page size), else assuming an A4-wide page; never below half the box. 0 = as found"},
    {"key": "upright", "type": "bool", "label": "Turn photos upright at the start of Step 3", "default": True,
     "help": "Every photo is shown to the image model (cur8-ml) four ways round. When another way round is clearly the "
             "right way up it is turned - by setting its orientation tag (no pixels re-saved, easy to undo); unsure ones "
             "get a Turn upright? card on the Review tab"},
    {"key": "upright_auto_margin", "type": "float", "label": "Turn without asking from (model margin)", "default": 6.0,
     "help": "How much better the turned picture must score as 'upright' before Cur8 turns it without asking. Lower = "
             "more turned automatically, more risk of a wrong turn. Faces found only that way round also count as sure"},
    {"key": "upright_review_margin", "type": "float", "label": "Ask about a turn from (model margin)", "default": 2.5,
     "help": "From here up to the margin above, the photo gets a Turn upright? card instead. Below it nothing happens"},
    {"key": "dup_quality_margin", "type": "float", "label": "Keep a smaller duplicate only if its quality is better by",
     "default": 15.0,
     "help": "Of two copies, Cur8 keeps the one showing the most picture once plain borders (white, black or any flat "
             "colour) are trimmed; the DPI label is ignored. A smaller copy is kept instead only when cur8-enhance scores "
             "its quality (0-100) at least this many points higher and it is at least as sharp. Step 3 needs cur8-enhance "
             "running for this (Settings > External tools > cur8-enhance)"},
    {"key": "album_score", "type": "float", "label": "Album pages: also ask about camera photos scoring at least",
     "default": 0.05,
     "help": "Ollama is asked whether a photo is a page holding several photos when it has no camera in its EXIF "
             "(scans) or the image model's album/collage score (0-100) reaches this. Lower catches more camera "
             "photos of album pages but asks Ollama more often. Ollama's answer decides"},
    {"key": "ml_batch", "type": "int", "label": "Images per call to cur8-ml", "default": 32},
    {"key": "workers", "type": "int", "label": "Threads preparing images", "default": 6},
]

PPEXPORT = [
    {"key": "originals", "type": "path", "label": "PhotoPrism's originals folder (as Cur8 sees it)",
     "default": "/mnt/appdata/imagelibrary",
     "help": "Mount it read-only in the Cur8 container. Uses the PhotoPrism address and login in External tools"},
    {"key": "exclude", "type": "list", "label": "Leave out (folders or file names)",
     "default": ["imagepipe", "library", ".ppignore", "*.yml", "*.xmp"],
     "help": "Top-level folders or file-name patterns in the originals that aren't copied at all, photo files "
             "included (PhotoPrism's .yml sidecars; the .xmp sidecars from an earlier AI tagging run)"},
    {"key": "faces", "type": "choice", "label": "Faces to write", "choices": ["all", "manual"], "default": "all",
     "help": "all: every face PhotoPrism has a name for; manual: only faces you named yourself"},
    {"key": "favourite_tag", "type": "str", "label": "Favourite tag", "default": "Favourite",
     "help": "Favourites also get rating 5"},
    {"key": "review_tag", "type": "str", "label": "Tag for photos archived in PhotoPrism", "default": "Review"},
    {"key": "private_tag", "type": "str", "label": "Tag for private photos", "default": "Private"},
    {"key": "album_prefix", "type": "str", "label": "Albums go under this tag", "default": "Albums",
     "help": "Each album is written as a keyword and as <this>|<album> (digiKam/Lightroom tag tree)"},
    {"key": "dry_run_sample", "type": "int", "label": "Dry run: test the writes on this many files", "default": 200,
     "help": "The dry run also really copies, writes and checks this many files (spread across the library, "
             "mostly ones that get something written) in a temporary folder, deleted afterwards. 0 = off"},
]

STEP5 = [
    {"key": "enhance", "type": "bool", "label": "Enhance photos", "default": True},
    {"key": "describe", "type": "bool", "label": "AI description and tags (Ollama)", "default": True},
    {"key": "faces", "type": "bool", "label": "Faces (People tab)", "default": True},
    {"key": "manual_check", "type": "bool", "label": "Manual check of every enhancement", "default": False,
     "help": "On: nothing is decided automatically - every enhanced photo goes to the viewer (Review tab, "
             "Enhancement) with the recommended choice picked"},
    {"key": "skip_restore_score", "type": "float", "label": "Already good: no AI restore from this score",
     "default": 70.0, "help": "Quality 0-100 (MUSIQ + TOPIQ). These photos only get auto-levels, kept only if it scores higher"},
    {"key": "upscale_below_px", "type": "int", "label": "Upscale 2x when the long edge is under (px)", "default": 2000},
    {"key": "keep_gain_pct", "type": "float", "label": "Keep enhanced automatically when the score is up (%)",
     "default": 10.0},
    {"key": "face_same", "type": "float", "label": "Faces unchanged at this similarity or more", "default": 0.80},
    {"key": "face_changed", "type": "float", "label": "Faces changed below this similarity", "default": 0.60,
     "help": "Between the two: the viewer"},
    {"key": "blurry_score", "type": "float", "label": "Blurry below this score", "default": 30.0},
    {"key": "accidental_score", "type": "float", "label": "Accidental: score below this and the vision model agrees",
     "default": 20.0},
    {"key": "corrupt_pct", "type": "float", "label": "Corrupt: more of the picture damaged than (%)", "default": 50.0,
     "help": "Moved to excluded/10-corrupt automatically, no card"},
    {"key": "face_auto", "type": "float", "label": "Auto-tag faces at this match or more", "default": 0.68,
     "help": "ArcFace cosine similarity"},
    {"key": "face_suggest", "type": "float", "label": "Ask \"Is this ...?\" from this match", "default": 0.50},
    {"key": "face_group", "type": "float", "label": "Group unknown faces this alike", "default": 0.55},
    {"key": "max_keywords", "type": "int", "label": "AI tags per photo (at most)", "default": 10},
    {"key": "min_free_gpu_mb", "type": "int", "label": "Free GPU memory needed (MB)", "default": 3000},
    {"key": "service_wait_minutes", "type": "int", "label": "Wait for cur8-enhance / Ollama (minutes)", "default": 60},
    {"key": "test_count", "type": "int", "label": "Photos in the Enhance test", "default": 200},
    {"key": "aeye_description_patterns", "type": "list", "label": "A-Eye descriptions (regular expressions)",
     "optional": True, "help": "From the A-Eye scan (Tools tab): descriptions matching one of these are A-Eye's and are "
                               "replaced by Cur8's (the old text is kept in Cur8's database)"},
    {"key": "aeye_keyword_patterns", "type": "list", "label": "A-Eye keywords (wildcards, e.g. aeye*)",
     "optional": True, "help": "Keywords matching one of these are taken out of photos whose description is A-Eye's"},
]

SCHEMA = [
    {"section": None, "label": "General", "fields": TOP},
    {"section": "catalogue", "label": "Catalogue", "fields": CATALOGUE},
    {"section": "notify", "label": "Notifications", "fields": NOTIFY},
    {"section": "tools", "label": "External tools", "optional": True, "fields": TOOLS,
     "help": "Where each outside tool is. Saved in cur8.yml (passwords and keys too). Test checks a tool "
             "from this container, using what is typed in the form, saved or not."},
    {"section": "triage", "label": "Triage", "optional": True, "fields": TRIAGE},
    {"section": "endpoints", "label": "Endpoints", "optional": True, "fields": [
        {"key": "move_list", "type": "multi", "label": "Show in the Review tab's Move to list", "choices": [],
         "default": [],
         "help": "Every place a file can end up: each sorted category (and the pipeline it feeds), excluded folder and "
                 "quarantine folder. Ticked ones are offered in the Review tab's Move to list. A category you add later "
                 "is listed here unticked. Without this section the starting set is used"}],
     "help": "Destinations offered on the Review tab (#119). The list is filled from your categories and folders"},
    {"section": "step5", "label": "Step 5", "optional": True, "fields": STEP5,
     "help": "Enhance, describe, faces (#11). Uses cur8-enhance and Ollama (External tools). Starting values - "
             "check them with the Enhance test on the Tools tab."},
    {"section": "phase4", "label": "Phase 4", "optional": True, "fields": PHASE4,
     "help": "Stage 7 dates and stage 8 location (#130). Dates: set by hand > camera EXIF > Takeout > XMP sidecar > "
             "file name > folder/album (a guess); never the file's modified time. Location: time neighbours, then "
             "GeoCLIP / Ollama guesses written as place keywords after review."},
    {"section": "phase3", "label": "Phase 3", "optional": True, "fields": PHASE3,
     "help": "Classify, similar duplicates and RAW working copies. Uses cur8-ml and Ollama (External tools)."},
    {"section": "photoprism_export", "label": "PhotoPrism export", "optional": True, "fields": PPEXPORT,
     "help": "Copies PhotoPrism's originals into <filestack>/imagepipe/intake/photoprism with your PhotoPrism work "
             "written into the copies; anything else goes to <filestack>/triage/intake/photoprism."},
    {"section": "phase2", "label": "Phase 2", "optional": True, "fields": PHASE2,
     "help": "Stages 1, 2 and 4: month batches into <filestack>/imagepipe/processing/, IDs written into the files, "
             "exact duplicates out, conflicts to the Conflicts tab. Uses the triage section's filestack and categories."},
]
