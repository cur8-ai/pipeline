"""Partial-corruption check (Step 5, first, before enhancement - 0.14.0 #11).

How much of a picture is damaged, as a share 0-100: the file ends early, grey or solid-colour bands, repeated
rows, or a colour-smeared lower part. Damaged rows are rows identical to the row above that are either textured
(smear: the same colours dragged down the picture), the grey a decoder fills missing data with, or anything at all
when the file ends early. Plain even areas of a real photo (sky, a white wall, black night) aren't counted unless
the file is cut short, so they don't look like damage.
"""

from __future__ import annotations

import warnings

from PIL import Image, ImageFile, ImageOps


def damaged_share(path) -> tuple[float, str]:
    """(share 0-100 of the picture that is damaged, why) - (100, reason) if it doesn't open at all."""
    import numpy as np

    truncated = False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            with Image.open(path) as im:
                im.load()
        except OSError as exc:
            if "truncated" not in str(exc).lower() and "premature" not in str(exc).lower():
                return 100.0, f"doesn't open: {exc}"[:200]
            truncated = True
        except Exception as exc:  # noqa: BLE001
            return 100.0, f"doesn't open: {type(exc).__name__}: {exc}"[:200]
        old = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            with Image.open(path) as im:
                try:
                    im = ImageOps.exif_transpose(im)
                except Exception:  # noqa: BLE001
                    pass
                im = im.convert("RGB")
                w, h = im.size
                small = im.resize((min(256, w), max(64, min(512, h))), Image.Resampling.BOX)
        except Exception as exc:  # noqa: BLE001
            return 100.0, f"doesn't decode: {type(exc).__name__}: {exc}"[:200]
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = old
    a = np.asarray(small).astype(np.int16)
    same = np.zeros(a.shape[0], dtype=bool)
    same[1:] = np.abs(a[1:] - a[:-1]).max(axis=(1, 2)) <= 1
    std = a.std(axis=1).mean(axis=1)   # how much each row varies along its width
    mean = a.mean(axis=(1, 2))
    sat = (a.max(axis=2) - a.min(axis=2)).mean(axis=1)
    grey_fill = (np.abs(mean - 128) <= 10) & (sat <= 6) & (std <= 3)
    textured = std > 3
    bad = same & (textured | grey_fill | truncated)
    if same.any():  # the first row of a repeated band counts too
        bad[:-1] |= bad[1:] & same[1:]
    share = 100.0 * bad.sum() / len(bad)
    whys = []
    if truncated:
        whys.append("the file ends early")
    if (bad & grey_fill).any():
        whys.append("grey bands")
    if (bad & textured).any():
        whys.append("repeated / smeared rows")
    return round(float(share), 1), ", ".join(whys) or "no damage seen"
