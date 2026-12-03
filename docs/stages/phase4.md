# Phase 4 - dates and location (stages 7 and 8)

Added in 0.10.0 (#130). Runs batch by batch once phase 3 has finished a batch: stage 7 over the whole batch first,
then stage 8. Run tab → **Step 6 - Phase 4**: **Phase 4 (dry run)** (writes nothing; report on the Reports tab),
then **Phase 4 - writes into the photos**. CLI: `cur8 phase4 run [--batch B | --count N | --all] [--dry-run]`.
Settings → **Phase 4**.

## Stage 7 - dates

Sources, first good one wins:

1. **Set by hand** - a date chosen on the Conflicts tab (PhotoPrism manual dates were already written into EXIF).
2. **Camera EXIF** date taken.
3. **Google Takeout** JSON "photo taken" time (converted to local time).
4. **XMP sidecar** date.
5. A full date in the photo's **first file name** (phone and app names such as `IMG_20190101_123456`,
   `IMG-20190101-WA0001`, `Screenshot_...`).
6. **Folder / album name / caption** - year or month: a guess, tagged `date/possible`; never overwrites a real date.

The file's modified time is **never** used: a photo with no date from these is `undated`.

**Scans** (a scanner as the "camera", and photos split from album pages): a scanner date from **Scans: a scanner
date from this year on is the scan date** (1995) on is when the print was scanned, so EXIF, file-name and sidecar
dates are ignored and removed. An earlier date on a scan was set on purpose (0.10.1, #138): it's kept as a guess
(`date/possible`). Order for scans: folder / album / caption year, then that earlier scan date, else undated.

**Clearly wrong** dates are removed and the next source is used:

- a date in the future - and a future **create date** is removed with nothing put in its place;
- a date before **Digital-camera dates before this year are wrong** (1990) on a photo from a digital camera;
- a camera's unset clock (1 January 1970/1980/2000-2010 at midnight, 1 am or noon).

A camera date and a file-name date more than a day apart aren't decided: a **date** card goes to the Conflicts tab.

## Stage 8 - location

Existing GPS is never overwritten.

- **Applied automatically:** the same camera has a GPS photo **before and after** within
  **Time neighbours: within** (2 hours), and those two are within **before and after within** (5 km) of each
  other. The photo gets GPS between them (by time), tagged `location/estimated`.
- **Review (Conflicts tab, *locations*):** only one such photo within 2 hours, or the two are more than 5 km
  apart. Choose one of them, or *leave it without a location*.
- **Place guesses (Conflicts tab, *place guesses*), 0.10.1 (#137):** for photos still without a location -
  - **your own photos** (main guesser, **Guess places from your own look-alike photos**): the 10 most similar-looking
    photos you have with a place (camera GPS, or a place you accepted); when several are in one place (within
    25 km), that place is suggested. Confidence = how many of the 10 agree, lowered when even the closest isn't
    very alike. It can only suggest places you've been. **It learns:** a place you accept becomes an example; a
    place you reject (*leave it without a location*) isn't suggested again for look-alike scenes.
  - **GeoCLIP, limited to your places** (second opinion, **GeoCLIP second opinion**): GeoCLIP may only answer with
    the places of your own photos plus the towns of the primary and secondary countries (NZ/AU when none is set).
  - Both agree (within 25 km): one candidate, more confident. They disagree: the card shows both.
  - **Ollama** is asked when neither reaches the threshold (landmarks, signs).

  A guess at **Place guesses: review from** (60 %) or more becomes a card; below that nothing is written.
  Accepting one writes a **place keyword** (`Places/<place>`), `location/possible` and `location/confidence-<n>` -
  **never GPS coordinates**. (0.10.0's plain, world-wide GeoCLIP was dropped: on 2 Dec it was 43 % within 25 km and
  73 % in the right country even when 80-100 % sure, and wrong on Wairakei → Yellowstone.)
- GeoCLIP isn't asked about photos the image model calls indoors or close-ups, nor - unless **Also guess places
  for scans and album photos** is ticked - about scans and album-split photos.
- **Default country, 0.12.0 (#5):** set **Primary country** (and optionally **Secondary country**) in
  Settings → Phase 4. Blank (the default) leaves all of this off.
  1. Every place guess starts from the primary country. Ollama is told most photos were taken there and to assume
     it unless it sees clear evidence of somewhere else; the secondary country is the next hint.
  2. A guess that moves a photo **out of** the primary country (or whose country isn't known) needs
     **Place guesses outside the primary country: from** (80 %); guesses inside it use the usual 60 %.
  3. A photo still unplaced - nothing found, indoors / close-up, or a scan - gets the primary country as a keyword
     (`Places/<country>`) plus a pin at the country's centre (approximate centre points, from the countryinfo data),
     tagged `location/assumed`. **No Conflicts card**: filter on `location/assumed` to fix any later. The manifest
     keeps no GPS for it, so an assumed pin is never used as a time neighbour or a look-alike example.
  4. Existing GPS is never changed, and photos with a location card waiting are left to the card.

GeoCLIP's confidence is the share of its top 50 guesses lying within 200 km of its best one: how sure it is of
the area, not of the exact spot. It needs the cur8-ml image from 0.10.0 or later.

## The place guess test

Run tab → Step 6 → **GeoCLIP test** (`cur8 phase4 geotest [--count 200]`) changes nothing. It finds up to 200
scans whose place is known - from a `Places/` keyword, an album name or a folder name, matched to NZ/AU towns
(elsewhere only from a `Places/` keyword), with ordinary words that are also town names ("ball", "research" ...)
never counting - and up to 200 camera photos with real GPS. It asks each guesser - plain GeoCLIP, GeoCLIP limited
to your places, and your own photos (leaving out the same camera's photos within a day, so it can't copy the same
outing) - and reports per confidence band how many were right within 25 km, within 200 km and in the same country
(`reports/phase4/geotest-*.md` and `.csv`). It decides the threshold and whether scans get place guesses.
