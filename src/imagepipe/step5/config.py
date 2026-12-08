"""Settings for Step 5 (0.14.0, #11): the `step5` section. Starting values decided 7-8 Dec 2026, to be refined
after the Enhance test."""

from __future__ import annotations

from dataclasses import dataclass, field, fields

from imagepipe.config import ConfigError


@dataclass
class Step5Config:
    enhance: bool = True               # enhancement on/off
    describe: bool = True              # AI description and tags (Ollama) on/off
    faces: bool = True                 # face matching (cur8-enhance) and the People tab on/off
    manual_check: bool = False         # Manual check of every enhancement: nothing decided automatically
    skip_restore_score: float = 70.0   # quality this high or more: no AI restore, auto-levels only
    upscale_below_px: int = 2000       # 2x larger only when the long edge is under this
    keep_gain_pct: float = 10.0        # enhanced kept automatically when the score is up this much (and faces same)
    face_same: float = 0.80            # ArcFace similarity original vs enhanced: this or more = faces unchanged
    face_changed: float = 0.60         # ... below this = faces changed (enhanced discarded); between: viewer
    blurry_score: float = 30.0         # quality after enhancement below this = quality/blurry
    accidental_score: float = 20.0     # very low score + the vision model says accidental = quality/accidental
    corrupt_pct: float = 50.0          # more of the picture damaged than this = moved to excluded/10-corrupt
    face_auto: float = 0.68            # ArcFace cosine similarity: auto-tagged at or above this
    face_suggest: float = 0.50         # ... from here up to face_auto: an "Is this ...?" card
    face_group: float = 0.55           # unknown faces this alike are one group card
    max_keywords: int = 10             # AI tags per photo
    min_free_gpu_mb: int = 3000        # each GPU sub-step waits for this much free GPU memory
    service_wait_minutes: int = 60     # cur8-enhance / Ollama down: wait and retry this long before stopping
    test_count: int = 200              # photos in the Enhance test
    aeye_description_patterns: list[str] = field(default_factory=list)  # regexes: descriptions written by A-Eye
    aeye_keyword_patterns: list[str] = field(default_factory=list)      # wildcards: keywords written by A-Eye


FLOATS = ("skip_restore_score", "keep_gain_pct", "face_same", "face_changed", "blurry_score", "accidental_score",
          "corrupt_pct", "face_auto", "face_suggest", "face_group")
INTS = ("upscale_below_px", "max_keywords", "min_free_gpu_mb", "service_wait_minutes", "test_count")
BOOLS = ("enhance", "describe", "faces", "manual_check")
LISTS = ("aeye_description_patterns", "aeye_keyword_patterns")


def parse_step5(data) -> Step5Config:
    if data is None:
        return Step5Config()
    if not isinstance(data, dict):
        raise ConfigError("'step5' must be a mapping")
    known = {f.name for f in fields(Step5Config)}
    unknown = {str(k) for k in data} - known
    if unknown:
        raise ConfigError(f"Unknown key(s) in 'step5': {', '.join(sorted(unknown))}")
    d = Step5Config()
    vals: dict = {}
    try:
        for k in FLOATS:
            vals[k] = float(data.get(k, getattr(d, k)))
        for k in INTS:
            vals[k] = int(data.get(k, getattr(d, k)))
        for k in BOOLS:
            v = data.get(k, getattr(d, k))
            vals[k] = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
        for k in LISTS:
            v = data.get(k) or []
            if not isinstance(v, list):
                raise ValueError(f"{k} must be a list")
            vals[k] = [str(x) for x in v if str(x).strip()]
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"step5: {exc}") from exc
    cfg = Step5Config(**vals)
    for k in ("skip_restore_score", "blurry_score", "accidental_score", "corrupt_pct", "keep_gain_pct"):
        if not 0 <= getattr(cfg, k) <= 100:
            raise ConfigError(f"step5: {k} must be 0-100")
    for k in ("face_same", "face_changed", "face_auto", "face_suggest", "face_group"):
        if not 0 <= getattr(cfg, k) <= 1:
            raise ConfigError(f"step5: {k} must be 0-1 (cosine similarity)")
    if cfg.face_changed > cfg.face_same:
        raise ConfigError("step5: face_changed must not be above face_same")
    if cfg.face_suggest > cfg.face_auto:
        raise ConfigError("step5: face_suggest must not be above face_auto")
    if cfg.max_keywords < 0 or cfg.upscale_below_px < 0 or cfg.test_count < 1:
        raise ConfigError("step5: max_keywords and upscale_below_px must be 0 or more, test_count at least 1")
    import re

    for p in cfg.aeye_description_patterns:
        try:
            re.compile(p)
        except re.error as exc:
            raise ConfigError(f"step5: A-Eye description pattern '{p}': {exc}") from exc
    return cfg
