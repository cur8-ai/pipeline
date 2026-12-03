"""Settings for phase 4 (stage 7 dates, stage 8 location): the `phase4` section (#130)."""

from __future__ import annotations

from dataclasses import dataclass, fields

from imagepipe.config import ConfigError


@dataclass
class Phase4Config:
    neighbour_hours: float = 2.0      # time neighbours: same-camera GPS photos this close in time
    neighbour_km: float = 5.0         # ... and the before/after ones this close to each other (else review)
    guess_confidence: float = 60.0    # % - GeoCLIP / Ollama place guesses from here up go to review; below: ignored
    geoclip: bool = True              # guess places from the picture (cur8-ml GeoCLIP) when nothing else works
    geoclip_scans: bool = False       # also for scans and album-split photos (decided after the GeoCLIP test)
    digital_since: int = 1990         # a digital-camera date before this year is wrong
    scan_dates_from: int = 1995       # a scanner date from this year on is the scan date; earlier: set on purpose
    own_photos: bool = True           # guess places from your own look-alike photos with GPS (#137)
    use_ollama: bool = True           # Ollama as a tie-breaker when GeoCLIP is unsure (landmarks, signs)
    primary_country: str = ""         # ISO code, e.g. NZ: where most photos are; the start point to disprove (#5)
    secondary_country: str = ""       # ... the next hint when it isn't the primary country
    out_of_country_confidence: float = 80.0  # % - a guess outside the primary country needs this much


def parse_phase4(data) -> Phase4Config:
    if data is None:
        return Phase4Config()
    if not isinstance(data, dict):
        raise ConfigError("'phase4' must be a mapping")
    known = {f.name for f in fields(Phase4Config)}
    unknown = {str(k) for k in data} - known
    if unknown:
        raise ConfigError(f"Unknown key(s) in 'phase4': {', '.join(sorted(unknown))}")
    d = Phase4Config()

    def flag(k):
        v = data.get(k, getattr(d, k))
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")

    try:
        cfg = Phase4Config(
            neighbour_hours=float(data.get("neighbour_hours", d.neighbour_hours)),
            neighbour_km=float(data.get("neighbour_km", d.neighbour_km)),
            guess_confidence=float(data.get("guess_confidence", d.guess_confidence)),
            geoclip=flag("geoclip"),
            geoclip_scans=flag("geoclip_scans"),
            digital_since=int(data.get("digital_since", d.digital_since)),
            scan_dates_from=int(data.get("scan_dates_from", d.scan_dates_from)),
            own_photos=flag("own_photos"),
            use_ollama=flag("use_ollama"),
            primary_country=str(data.get("primary_country") or "").strip(),
            secondary_country=str(data.get("secondary_country") or "").strip(),
            out_of_country_confidence=float(data.get("out_of_country_confidence", d.out_of_country_confidence)),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"phase4: {exc}") from exc
    if not 0 < cfg.neighbour_hours <= 48 or not 0 < cfg.neighbour_km <= 500:
        raise ConfigError("phase4: neighbour_hours must be 0-48 and neighbour_km 0-500")
    if not 0 <= cfg.guess_confidence <= 100:
        raise ConfigError("phase4: guess_confidence must be 0-100")
    from imagepipe.phase4.countries import code_of

    for k in ("primary_country", "secondary_country"):
        v = getattr(cfg, k)
        if v:
            code = code_of(v)
            if code is None:
                raise ConfigError(f"phase4: {k} '{v}' isn't a country (use its two-letter code, e.g. NZ)")
            setattr(cfg, k, code)
    if cfg.secondary_country and not cfg.primary_country:
        raise ConfigError("phase4: secondary_country needs primary_country")
    if cfg.secondary_country and cfg.secondary_country == cfg.primary_country:
        cfg.secondary_country = ""
    if not 0 <= cfg.out_of_country_confidence <= 100:
        raise ConfigError("phase4: out_of_country_confidence must be 0-100")
    if not 1826 <= cfg.digital_since <= 2100:
        raise ConfigError("phase4: digital_since must be a year")
    return cfg
