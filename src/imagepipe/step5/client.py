"""Talking to cur8-enhance and Ollama for Step 5."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

from imagepipe.phase3.features import MLDown, MLError, _post


class ServiceDown(Exception):
    pass


class PhotoError(ValueError):
    """The service couldn't do this one picture (recorded against it; the run carries on)."""


class Enhance:
    def __init__(self, url: str):
        if not url:
            raise ServiceDown("cur8-enhance isn't set up (Settings > External tools > cur8-enhance)")
        self.url = url.rstrip("/")

    def health(self) -> dict:
        try:
            with urllib.request.urlopen(f"{self.url}/health", timeout=30) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ServiceDown(f"can't reach cur8-enhance at {self.url}: {exc}") from exc

    def _call(self, path: str, body: dict, timeout: int = 900) -> dict:
        try:
            return _post(f"{self.url}{path}", body, timeout=timeout)
        except MLDown as exc:
            raise ServiceDown(f"cur8-enhance: {exc}") from exc
        except MLError as exc:  # it answered with an error about this picture
            raise PhotoError(str(exc)) from exc

    def score(self, data: list[bytes]) -> list[float]:
        return [float(x) for x in self._call("/score", {"images": [b64(d) for d in data]})["scores"]]

    def enhance(self, data: bytes, restore: bool, upscale: bool, fmt: str) -> tuple[bytes, list[str]]:
        res = self._call("/enhance", {"image": b64(data), "restore": restore, "upscale": upscale, "format": fmt})
        return base64.b64decode(res["image"]), list(res.get("steps") or [])

    def faces(self, data: bytes) -> list[dict]:
        return list(self._call("/faces", {"image": b64(data)}).get("faces") or [])

    def unload(self) -> None:
        try:
            self._call("/unload", {}, timeout=120)
        except ServiceDown:
            pass


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


DESCRIBE_PROMPT = (
    "Look at this photo. Answer in JSON with these keys:\n"
    '"description": one or two plain English sentences saying what the photo shows (people by what they do, '
    "not who they are; no guesses about names, dates or places),\n"
    '"tags": up to {n} single English words or short phrases for searching, lowercase and singular '
    '(for example "beach", "dog", "wedding"),\n'
    '"document": true if the picture is a document - a letter, receipt, form, certificate or a page of text - '
    "rather than a photo,\n"
    '"accidental": true if it looks taken by accident - the floor, the inside of a pocket, a blank or black frame, '
    "a finger over the lens.\n"
    "Only JSON."
)


def ollama_health(ollama: tuple[str, str]) -> None:
    import urllib.request

    url, _model = ollama
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/api/tags", timeout=30) as r:
            r.read()
    except Exception as exc:  # noqa: BLE001
        raise ServiceDown(f"can't reach Ollama at {url}: {exc}") from exc


def describe(ollama: tuple[str, str], jpeg: bytes, max_tags: int, temperature: float = 0.0) -> dict:
    """Ask the vision model (Ollama) about one photo. The answer is capped in length and repeats are penalised, so
    the model can't loop (#21)."""
    url, model = ollama
    try:
        res = _post(f"{url.rstrip('/')}/api/generate", {
            "model": model, "prompt": DESCRIBE_PROMPT.replace("{n}", str(max_tags)), "images": [b64(jpeg)],
            "stream": False, "format": "json",
            "options": {"temperature": temperature, "num_predict": 400, "repeat_penalty": 1.2, "repeat_last_n": 128}},
            timeout=600)
    except MLDown as exc:
        raise ServiceDown(f"Ollama: {exc}") from exc
    except MLError as exc:  # it answered with an error about this photo (e.g. a repeat loop)
        raise PhotoError(str(exc)) from exc
    try:
        ans = json.loads(res.get("response") or "{}")
    except ValueError:
        ans = {}
    if not isinstance(ans, dict):
        ans = {}
    desc = " ".join(str(ans.get("description") or "").split())[:500]
    tags = []
    for t in ans.get("tags") or []:
        t = " ".join(str(t).lower().split()).strip(" .,;")
        if t and t not in tags and len(t) <= 40:
            tags.append(t)
    return {"description": desc, "tags": tags[:max_tags], "document": ans.get("document") is True,
            "accidental": ans.get("accidental") is True}


def describe_retry(ollama: tuple[str, str], jpeg: bytes, max_tags: int) -> dict:
    """describe(), asked once more (a little less strict) when the model loops or answers with nothing; still
    nothing -> PhotoError, so the photo isn't marked described and the next run asks again (#17)."""
    last = None
    for temp in (0.0, 0.4):
        try:
            ans = describe(ollama, jpeg, max_tags, temp)
        except PhotoError as exc:
            last = exc
            continue
        if ans["description"]:
            return ans
        last = PhotoError("the vision model gave an empty answer")
    raise PhotoError(f"no description after a retry: {last}")


def ollama_unload(ollama: tuple[str, str] | None) -> None:
    """Tell Ollama to let the model go now (keep_alive 0), so the GPU is free for the next job."""
    if not ollama:
        return
    url, model = ollama
    try:
        _post(f"{url.rstrip('/')}/api/generate", {"model": model, "keep_alive": 0}, timeout=60)
    except Exception:  # noqa: BLE001 - only a courtesy
        pass


def wait_for(check, what: str, minutes: int, say) -> None:
    """Call check() until it works; down longer than `minutes` -> ServiceDown (the run stops cleanly)."""
    start = time.monotonic()
    while True:
        try:
            check()
            return
        except ServiceDown as exc:
            if time.monotonic() - start > minutes * 60:
                raise ServiceDown(f"{what} stayed down for {minutes} min: {exc}") from exc
            say(f"{what} isn't answering ({exc}) - retrying in a minute")
            time.sleep(60)
