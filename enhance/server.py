"""cur8-enhance: the GPU helper for Cur8 Step 5 (0.14.0, #11).

A small HTTP service (no web framework). Cur8 sends one picture at a time (base64, the whole file):

    GET  /health   -> {"ok", "device", "gpu": {name, total_mb, free_mb}|null, "loaded": [...], "can": {...}}
    POST /score    {"images": [base64...]}            -> {"scores": [0-100 ...]}
                   quality without a reference: the average of MUSIQ and TOPIQ (pyiqa), scaled 0-100
    POST /enhance  {"image": base64, "restore": bool, "upscale": bool, "format": "jpeg"|"png"}
                   -> {"image": base64, "steps": [...]}
                   auto-levels + white balance, sharpening, then (restore) Real-ESRGAN detail and GFPGAN faces;
                   2x larger only with upscale. The picture is turned upright first (EXIF orientation), so the
                   result needs Orientation 1.
    POST /faces    {"image": base64}  -> {"faces": [{"box": [x, y, w, h] (shares of the upright picture,
                   top-left corner), "score", "emb": [512 floats, L2-normalised]}...], "width", "height"}
                   InsightFace (RetinaFace detection + ArcFace embeddings)
    POST /unload   -> {"ok": true}   every model leaves the GPU (Cur8 runs one GPU job at a time)

Models are downloaded on first use into /models (HF_HOME, TORCH_HOME, INSIGHTFACE_HOME); mount a volume there.
"Bringing Old Photos Back to Life" isn't included: it has no maintained package (see docs/stages/step5.md).
"""

from __future__ import annotations

import base64
import gc
import io
import json
import logging
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("cur8-enhance")
MAX_BODY = 512 * 1024 * 1024
MODELS = os.environ.get("MODELS", "/models")
WEIGHTS = {
    "realesrgan": ("RealESRGAN_x2plus.pth",
                   "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"),
    "gfpgan": ("GFPGANv1.4.pth", "https://github.com/TencentARC/GFPGAN/releases/download/v1.3.0/GFPGANv1.4.pth"),
}
# FFHQ 512x512 positions of the five face landmarks (eyes, nose, mouth corners) - GFPGAN's alignment
FFHQ5 = [(192.98, 239.95), (318.90, 240.19), (256.63, 314.02), (201.26, 371.41), (313.09, 371.15)]


# -- pure-numpy/Pillow parts (also used without a GPU) -----------------------------------------------
def decode(b64: str):
    from PIL import Image, ImageOps

    im = Image.open(io.BytesIO(base64.b64decode(b64)))
    return ImageOps.exif_transpose(im).convert("RGB")


def encode(im, fmt: str = "jpeg") -> str:
    buf = io.BytesIO()
    if fmt == "png":
        im.save(buf, "PNG")
    else:
        im.save(buf, "JPEG", quality=95, subsampling=0)
    return base64.b64encode(buf.getvalue()).decode()


def auto_levels(im):
    """Grey-world white balance, then stretch each channel between its 0.5 and 99.5 percentiles."""
    import numpy as np
    from PIL import Image

    a = np.asarray(im).astype(np.float32)
    means = a.reshape(-1, 3).mean(axis=0)
    a *= means.mean() / np.maximum(means, 1.0)
    lo, hi = np.percentile(a.reshape(-1, 3), (0.5, 99.5), axis=0)
    a = (a - lo) / np.maximum(hi - lo, 1.0) * 255.0
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def sharpen(im):
    from PIL import ImageFilter

    return im.filter(ImageFilter.UnsharpMask(radius=1.6, percent=60, threshold=3))


class Backend:
    """The GPU models, each loaded when first needed and dropped by unload()."""

    def __init__(self):
        import torch

        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.models: dict = {}
        self.lock = threading.Lock()

    # -- bookkeeping
    def gpu(self) -> dict | None:
        if self.device != "cuda":
            return None
        free, total = self.torch.cuda.mem_get_info()
        return {"name": self.torch.cuda.get_device_name(0), "total_mb": total // 2**20, "free_mb": free // 2**20}

    def unload(self) -> None:
        with self.lock:
            self.models.clear()
            gc.collect()
            if self.device == "cuda":
                self.torch.cuda.empty_cache()

    def _weights(self, key: str) -> str:
        name, url = WEIGHTS[key]
        path = os.path.join(MODELS, name)
        if not os.path.isfile(path):
            os.makedirs(MODELS, exist_ok=True)
            log.info("downloading %s", url)
            urllib.request.urlretrieve(url, path + ".part")
            os.replace(path + ".part", path)
        return path

    def _spandrel(self, key: str):
        if key not in self.models:
            from spandrel import ModelLoader

            m = ModelLoader().load_from_file(self._weights(key))
            m.to(self.device).eval()
            if self.device == "cuda":
                m.half()
            self.models[key] = m
        return self.models[key]

    def _faces_app(self):
        if "faces" not in self.models:
            from insightface.app import FaceAnalysis

            app = FaceAnalysis(name="buffalo_l", root=os.environ.get("INSIGHTFACE_HOME", MODELS),
                               providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
                               allowed_modules=["detection", "recognition"])
            app.prepare(ctx_id=0 if self.device == "cuda" else -1, det_size=(640, 640))
            self.models["faces"] = app
        return self.models["faces"]

    def _iqa(self, name: str):
        key = f"iqa:{name}"
        if key not in self.models:
            import pyiqa

            self.models[key] = pyiqa.create_metric(name, device=self.device)
        return self.models[key]

    # -- tensors
    def _to_t(self, im):
        import numpy as np

        t = self.torch.from_numpy(np.asarray(im).astype(np.float32) / 255.0).permute(2, 0, 1).unsqueeze(0)
        t = t.to(self.device)
        return t.half() if self.device == "cuda" else t

    def _from_t(self, t):
        import numpy as np
        from PIL import Image

        a = t.squeeze(0).float().clamp(0, 1).permute(1, 2, 0).cpu().numpy()
        return Image.fromarray((a * 255.0 + 0.5).astype(np.uint8))

    def _run(self, model, im, tile: int = 512):
        """A spandrel model over the picture in overlapping tiles (keeps GPU memory low on big scans)."""
        from PIL import Image

        scale = int(getattr(model, "scale", 1) or 1)
        w, h = im.size
        out = Image.new("RGB", (w * scale, h * scale))
        pad = 16
        with self.torch.no_grad():
            for y in range(0, h, tile):
                for x in range(0, w, tile):
                    box = (max(0, x - pad), max(0, y - pad), min(w, x + tile + pad), min(h, y + tile + pad))
                    res = self._from_t(model(self._to_t(im.crop(box))))
                    inner = ((x - box[0]) * scale, (y - box[1]) * scale,
                             (min(w, x + tile) - box[0]) * scale, (min(h, y + tile) - box[1]) * scale)
                    out.paste(res.crop(inner), (x * scale, y * scale))
        return out

    # -- jobs
    def score(self, ims) -> list[float]:
        with self.lock:
            out = []
            for im in ims:
                im = im.copy()
                im.thumbnail((1024, 1024))
                t = self._to_t(im).float()
                with self.torch.no_grad():
                    musiq = float(self._iqa("musiq")(t).item())            # about 0-100
                    topiq = float(self._iqa("topiq_nr")(t).item()) * 100   # 0-1
                out.append(round((musiq + topiq) / 2.0, 2))
            return out

    def faces(self, im) -> dict:
        import numpy as np

        with self.lock:
            app = self._faces_app()
            w, h = im.size
            found = app.get(np.asarray(im)[:, :, ::-1])
            out = []
            for f in found:
                x1, y1, x2, y2 = [float(v) for v in f.bbox]
                emb = f.normed_embedding.astype(float).tolist() if getattr(f, "normed_embedding", None) is not None \
                    else []
                out.append({"box": [max(0.0, x1 / w), max(0.0, y1 / h), (x2 - x1) / w, (y2 - y1) / h],
                            "score": round(float(f.det_score), 3), "emb": emb,
                            "kps": [[float(a), float(b)] for a, b in f.kps] if getattr(f, "kps", None) is not None
                            else None})
            return {"faces": out, "width": w, "height": h}

    def restore_faces(self, im):
        """GFPGAN on each face: aligned to 512x512 by its five landmarks, restored, pasted back feathered."""
        import cv2
        import numpy as np
        from PIL import Image

        app = self._faces_app()
        arr = np.asarray(im).copy()
        found = app.get(arr[:, :, ::-1])
        if not found:
            return im, 0
        model = self._spandrel("gfpgan")
        n = 0
        for f in found:
            if getattr(f, "kps", None) is None or f.det_score < 0.6:
                continue
            M, _ = cv2.estimateAffinePartial2D(np.float32(f.kps), np.float32(FFHQ5), method=cv2.LMEDS)
            if M is None:
                continue
            face = cv2.warpAffine(arr, M, (512, 512), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            with self.torch.no_grad():
                res = model(self._to_t(Image.fromarray(face)))
            res = res[0] if isinstance(res, (tuple, list)) else res
            fixed = np.asarray(self._from_t(res))
            inv = cv2.invertAffineTransform(M)
            h, w = arr.shape[:2]
            back = cv2.warpAffine(fixed, inv, (w, h), flags=cv2.INTER_LINEAR)
            mask = cv2.warpAffine(np.ones((512, 512), np.float32), inv, (w, h))
            k = max(3, int(min(f.bbox[2] - f.bbox[0], f.bbox[3] - f.bbox[1]) / 10) | 1)
            mask = cv2.GaussianBlur(cv2.erode(mask, np.ones((k, k), np.uint8)), (k * 2 + 1, k * 2 + 1), 0)[..., None]
            arr = (back * mask + arr * (1 - mask)).astype(np.uint8)
            n += 1
        return Image.fromarray(arr), n

    def enhance(self, im, restore: bool, upscale: bool) -> tuple:
        from PIL import Image

        steps = ["auto-levels", "white balance", "sharpen"]
        with self.lock:
            out = sharpen(auto_levels(im))
            if restore or upscale:
                big = self._run(self._spandrel("realesrgan"), out)
                steps.append("Real-ESRGAN")
                out = big if upscale else big.resize(out.size, Image.Resampling.LANCZOS)
                if upscale:
                    steps.append("2x")
            if restore:
                out, n = self.restore_faces(out)
                if n:
                    steps.append(f"GFPGAN ({n} face(s))")
            return out, steps

    def health(self) -> dict:
        can = {}
        for mod in ("spandrel", "pyiqa", "insightface", "cv2"):
            try:
                __import__(mod)
                can[mod] = True
            except ImportError:
                can[mod] = False
        return {"ok": True, "device": self.device, "gpu": self.gpu(), "loaded": sorted(self.models), "can": can}


def make_handler(backend):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") in ("/health", ""):
                return self.send(backend.health())
            self.send({"error": "not found"}, 404)

        def do_POST(self):
            if self.path not in ("/score", "/enhance", "/faces", "/unload"):
                return self.send({"error": "not found"}, 404)
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self.send({"error": "body too large"}, 413)
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/unload":
                    backend.unload()
                    return self.send({"ok": True})
                if self.path == "/score":
                    imgs = req.get("images") or []
                    if not imgs:
                        return self.send({"error": "send at least one image"}, 400)
                    return self.send({"scores": backend.score([decode(b) for b in imgs])})
                if not req.get("image"):
                    return self.send({"error": "send an image"}, 400)
                im = decode(req["image"])
                if self.path == "/faces":
                    return self.send(backend.faces(im))
                out, steps = backend.enhance(im, bool(req.get("restore")), bool(req.get("upscale")))
                return self.send({"image": encode(out, req.get("format") or "jpeg"), "steps": steps,
                                  "width": out.size[0], "height": out.size[1]})
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                log.exception("%s failed", self.path)
                return self.send({"error": f"{type(exc).__name__}: {exc}"}, 500)

    return Handler


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    port = int(os.environ.get("PORT", "8040"))
    backend = Backend()
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(backend))
    log.info("cur8-enhance listening on :%d (%s)", port, backend.device)
    srv.serve_forever()


if __name__ == "__main__":
    main()
