# Configuration

Cur8 reads one YAML file. By default it looks for `/config/cur8.yml`;
override with `-c <file>` or the `CUR8_CONFIG` environment variable. The names from before 0.11.0 are still read:
`IMAGEPIPE_CONFIG`, `/config/imagepipe.yml` (when there is no `cur8.yml`) and `IMAGEPIPE_FILESTACK`.

After moving Cur8's own data folder (manifest, triage database, logs, reports), point the stored paths at the new
place once with `cur8 relocate-data --from <old folder> --to <new folder> [--dry-run]` (#143); files aren't touched.

All paths are paths **inside the container**. Map host folders to them in your
compose file. Unknown keys are rejected, so a typo is reported rather than
silently ignored.

## Top level

| Key | Required | Default | Meaning |
|---|---|---|---|
| `timezone` | no | `Australia/Brisbane` | Used for timestamps in the manifest, logs and reports |
| `id_prefix` | no | `IP` | New pipeline IDs start with this (1-4 capital letters), then 16 time-sortable characters. Changing it only affects new IDs |
| `id_prefixes_earlier` | no | `[]` | Prefixes used before; IDs with them are still recognised (the web UI adds the old prefix when it changes) |
| `manifest` | yes | | Path of the manifest database file |
| `log_dir` | yes | | Folder for daily log files |
| `reports_dir` | yes | | Folder for reports and CSV exports |
| `sources` | yes | | List of folders Cur8 reads from |
| `catalogue` | no | see below | Catalogue settings |
| `notify` | no | see below | Notification settings |
| `triage` | no | | Triage settings - see [Triage](stages/triage.md#configuration) |

## `sources`

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | Short unique name, used with `--source` |
| `path` | yes | Where Cur8 sees the folder (container path). Mount it read-only. |
| `host_path` | no | How the folder appears on the host. Used in reports and CSVs so paths make sense outside the container. |
| `exclude` | no | Glob patterns. A file or folder is skipped if its path relative to the source, or its name, matches. Example: `["@eaDir", "#recycle", "*/.Trash-*"]` |

## `catalogue`

| Key | Default | Meaning |
|---|---|---|
| `workers` | `8` | Parallel reader processes. Disk speed is usually the limit; more than the disks can feed doesn't help. |
| `hash` | `sha256` | `sha256` reads every byte to fingerprint each file (needed for duplicate finding). `none` skips it for a fast first look. |
| `read_image_metadata` | `true` | Read dimensions, EXIF, camera and date |
| `use_exiftool` | `true` | Use ExifTool for RAW and video details. Included in the Docker image. |
| `list_archive_contents` | `true` | List the files inside `.zip` archives (names, sizes, a type guessed from the name). Reads only the zip's index; nothing is extracted. RAR, 7z and gzip files are recorded as single files. |
| `batch_size` | `500` | Files per database commit |

## `notify`

| Key | Default | Meaning |
|---|---|---|
| `apprise_url` | `""` | Base URL of your Apprise API server |
| `apprise_key` | `""` | The Apprise config key that routes to your services |
| `tags` | `""` | Optional Apprise tag(s) |
| `events` | `[finished, error]` | Events that send a notification |

Notifications are off unless both `apprise_url` and `apprise_key` are set. See
[Notifications](notifications.md).

## `photoprism_export`

Optional. Uses the PhotoPrism address and login in `tools.photoprism` and the
triage section's filestack. See [PhotoPrism export](stages/ppexport.md).

| Key | Default | Meaning |
|---|---|---|
| `originals` | `/mnt/appdata/imagelibrary` | PhotoPrism's originals folder as the container sees it (mount it read-only) |
| `exclude` | `[imagepipe, library, .ppignore, "*.yml", "*.xmp"]` | Top-level folders or file-name patterns never copied - photo files and other files alike (the `.xmp` sidecars in the originals came from an earlier AI tagging run) |
| `faces` | `all` | `all`: every named face; `manual`: only faces you named |
| `favourite_tag` | `Favourite` | Tag for favourites (they also get rating 5) |
| `review_tag` | `Review` | Tag for photos archived in PhotoPrism |
| `private_tag` | `Private` | Tag for private photos |
| `album_prefix` | `Albums` | Albums are written as `<this>\|<album>` and `<this>/<album>` |
| `dry_run_sample` | `200` | The dry run also really copies, writes and checks this many files (temporary copies, deleted afterwards); `0` = off |

## `phase2`

Optional. Phase 2 also needs the `triage` section (it uses the filestack and the
categories whose pipeline is `imagepipe`).

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Phase 2 jobs refuse to run while this is false. Stays off until the PhotoPrism export exists |
| `batch_size` | `2000` | A month with more photos than this is split; undated photos go in batches this big |
| `burst_gap_seconds` | `2` | Photos from one camera this close together count as one burst... |
| `burst_min` | `3` | ...when there are at least this many (flagged only) |
| `low_res_pixels` | `1000` | A photo whose long edge is shorter is flagged low resolution |
| `file_name` | `{id}` | Kept photos are renamed to this plus their extension (Live Photo clip and RAW sidecar follow). Must start with `{id}`. Tokens: `{id}` `{date}` `{time}` `{year}` `{month}` `{day}` `{original}` (first name) `{camera}` `{place}` (from GPS); a token with no value is left out with its separator |
| `library_folders` | `{year}/{year}-{month}` | Folders in the library, used when photos move there (later stage). Tokens `{year}` `{month}` `{day}`; no date -> `undated` |

Changing `id_prefix`, `file_name` or `library_folders` in the web UI asks first:
only new IDs/photos use the new value; existing ones keep theirs.

The PDF check's setting is in the `triage` section: `pdf_text_words` (default
7) - see [Check PDFs](stages/triage.md#check-pdfs). (`pdf_photo_coverage` and
`pdf_text_chars` from 0.5.0-0.5.1 are still accepted but no longer used.)

## `phase3`

Optional. See [Phase 3](stages/phase3.md). Uses `tools.ml` (cur8-ml) and,
if set, `tools.ollama`.

| Key | Default | Meaning |
|---|---|---|
| `auto_similarity` | `97` | % - a duplicate is moved automatically at or above this on both checks |
| `review_similarity` | `90` | % - from here up to `auto_similarity` it goes to review; below, photos are different |
| `classify_auto` | `90` | % sure - a screenshot/meme/document call is applied automatically at or above this (never for photos with your work) |
| `classify_review` | `60` | % sure - below this Ollama is asked (if set up), else it goes to review as uncertain |
| `ocr_words` | `20` | Words read on an image that support a document call |
| `min_free_gpu_mb` | `3000` | Phase 3 won't start with less free GPU memory on cur8-ml |
| `use_ollama` | `true` | Ask Ollama about unsure images |
| `ml_batch` | `32` | Images per call to cur8-ml |
| `workers` | `6` | Threads preparing images |

`tools.ml.url` - cur8-ml, e.g. `http://10.10.1.30:8030`.
`tools.ollama.url`, `tools.ollama.model` - e.g. `http://10.10.1.30:11434`, `qwen2.5vl:7b`.

## `step5`

Optional (0.14.0, #11). See [Step 5](stages/step5.md). Uses `tools.enhance` (cur8-enhance) and `tools.ollama`.
Starting values decided 7-8 Dec 2026 - check them with the Enhance test.

| Key | Default | Meaning |
|---|---|---|
| `enhance` / `describe` / `faces` | `true` | Each part on or off |
| `manual_check` | `false` | Manual check of every enhancement: every photo goes to the viewer |
| `skip_restore_score` | `70` | Quality this high or more: no AI restore, auto-levels only (kept only if it scores higher) |
| `upscale_below_px` | `2000` | 2x larger only when the long edge is under this |
| `keep_gain_pct` | `10` | Enhanced kept automatically when the score is up this much and faces are unchanged |
| `face_same` / `face_changed` | `0.80` / `0.60` | ArcFace similarity original vs enhanced: unchanged / changed; between: viewer |
| `blurry_score` | `30` | Quality after enhancement below this: `quality/blurry` + Review card |
| `accidental_score` | `20` | Below this and the vision model says accidental: `quality/accidental` + Review card |
| `corrupt_pct` | `50` | More of the picture damaged than this: moved to `excluded/10-corrupt`, no card |
| `face_auto` | `0.68` | ArcFace cosine similarity: auto-tagged at or above this |
| `face_suggest` | `0.50` | From here up to `face_auto`: an "Is this ...?" card |
| `face_group` | `0.55` | Unknown faces this alike are one group card |
| `max_keywords` | `10` | AI tags per photo |
| `min_free_gpu_mb` | `3000` | Each GPU part waits for this much free GPU memory |
| `service_wait_minutes` | `60` | cur8-enhance / Ollama down or the GPU full: wait this long, then stop cleanly |
| `test_count` | `200` | Photos in the Enhance test |
| `aeye_description_patterns` | `[]` | Regular expressions: captions written by A-Eye (replaced) |
| `aeye_keyword_patterns` | `[]` | Wildcards: keywords written by A-Eye (taken out of those photos) |

`tools.enhance.url` - cur8-enhance, e.g. `http://127.0.0.1:8040`.
