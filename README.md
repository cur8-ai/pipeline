# Cur8

A repeatable, never-delete curator for a whole file vault - photos first (it started as ImagePipe), then
documents, email, code and the rest. Drop photos (and PDF scans of photos) into a funnel; Cur8 catalogues them, removes duplicates, sorts out
documents, screenshots and junk, fixes dates and locations, tags them, and hands
a clean library to PhotoPrism and Immich. Every new drop is checked against
everything that came before.

**Nothing is ever deleted.** Every file Cur8 takes out of the flow is moved
to an `/excluded/<reason>/` folder and logged with its original path.

## Status

Version 0.12.0: Triage, Fingerprinting, Cleanup and Enrich (phases 1-4) are built, with a web UI. Images:
`ghcr.io/cur8-ai/cur8` and `ghcr.io/cur8-ai/cur8-ml`. The library hand-off and later stages are being added in
phases - see [docs/roadmap.md](docs/roadmap.md).

## Quick start

```bash
cp config.example.yml config/cur8.yml       # edit it
cp compose.example.yml compose.yml          # edit the volume paths
docker compose build
docker compose run --rm cur8 catalogue --source photos
```

A web page for settings, running jobs and reviewing results: `cur8 serve`,
then open port 8020 - see [docs/web-ui.md](docs/web-ui.md).

Full documentation is in [`docs/`](docs/index.md) (build it with `mkdocs serve`).

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
