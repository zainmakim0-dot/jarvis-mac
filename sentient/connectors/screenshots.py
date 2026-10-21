"""Screenshots in the screencapture folder, OCR'd on-device with the Vision framework."""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, Iterator

from .. import store
from . import Connector
from ._util import fda_reason, tidy

PER_RUN = 300
NAME_RE = re.compile(r"^(Screenshot|Screen Shot|CleanShot|Bildschirmfoto|Capture d.écran|Captura de pantalla)",
                     re.I)
EXTS = {".png", ".jpg", ".jpeg", ".heic"}


def screenshot_folder() -> Path:
    """`defaults read com.apple.screencapture location`, else ~/Desktop."""
    try:
        p = subprocess.run(["defaults", "read", "com.apple.screencapture", "location"], capture_output=True,
                           text=True, timeout=3)
        loc = p.stdout.strip()
        if p.returncode == 0 and loc:
            path = Path(os.path.expanduser(loc))
            if path.is_dir():
                return path
    except Exception:  # noqa: BLE001
        pass
    return Path("~/Desktop").expanduser()


def vision_available() -> bool:
    try:
        import Vision  # noqa: F401
        return hasattr(Vision, "VNRecognizeTextRequest")
    except Exception:  # noqa: BLE001
        return False


def image_size(path: Path) -> tuple[int | None, int | None]:
    try:
        import Quartz
        from Foundation import NSURL
        src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
        if src is None:
            return None, None
        props = Quartz.CGImageSourceCopyPropertiesAtIndex(src, 0, None) or {}
        w, h = props.get("PixelWidth"), props.get("PixelHeight")
        return (int(w) if w is not None else None), (int(h) if h is not None else None)
    except Exception:  # noqa: BLE001
        return None, None


def ocr(path: Path) -> list[str]:
    """Recognised text lines, top-to-bottom then left-to-right (Vision, accurate + language correction)."""
    import objc
    import Vision
    from Foundation import NSURL
    with objc.autorelease_pool():
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(path)), None)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(True)
        res = handler.performRequests_error_([req], None)
        ok = res[0] if isinstance(res, tuple) else res
        if not ok:
            return []
        found = []
        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            bb = obs.boundingBox()  # normalised, origin bottom-left
            found.append((-round(bb.origin.y + bb.size.height, 2), bb.origin.x, str(cands[0].string())))
        found.sort()
        return [t for _, _, t in found]


class ScreenshotsConnector(Connector):
    name = "screenshots"

    def __init__(self, folder: Path | str | None = None, ocr_fn: Callable[[Path], list[str]] | None = None,
                 per_run: int | None = None) -> None:
        super().__init__()
        self._folder = Path(folder) if folder else None
        self.ocr_fn = ocr_fn
        self.per_run = per_run or PER_RUN

    @property
    def folder(self) -> Path:
        return self._folder or screenshot_folder()

    def check(self) -> tuple[bool, str]:
        if self.ocr_fn is None and not vision_available():
            return False, "The Vision framework isn't available (pyobjc-framework-Vision not installed?)"
        f = self.folder
        try:
            os.listdir(f)
        except PermissionError:
            return False, fda_reason(f"the screenshots folder ({f})")
        except (FileNotFoundError, NotADirectoryError):
            return False, f"Screenshot folder {f} doesn't exist"
        return True, "ok"

    def fetch(self, cursor: str | None, since: float) -> Iterator[store.Item]:
        try:
            after = float(cursor) if cursor else None
        except ValueError:
            after = None
        cands: list[tuple[float, str]] = []
        with os.scandir(self.folder) as it:
            for e in it:
                try:
                    if not e.is_file() or not NAME_RE.match(e.name) or Path(e.name).suffix.lower() not in EXTS:
                        continue
                    m = e.stat().st_mtime
                except OSError:
                    continue
                if (m > after) if after is not None else (m >= since):
                    cands.append((m, e.path))
        cands.sort()
        n = min(self.per_run, len(cands))
        while 0 < n < len(cands) and cands[n][0] == cands[n - 1][0]:
            n += 1  # never split screenshots sharing a timestamp across runs
        mark = after if after is not None else since
        fn = self.ocr_fn or ocr
        for m, p in cands[:n]:
            mark = max(mark, min(m, time.time()))
            path = Path(p)
            try:
                lines = fn(path)
            except Exception:  # noqa: BLE001 — unreadable image: skip it
                continue
            w, h = image_size(path)
            yield store.Item(source=self.name, ext_id=str(path), kind="screenshot", title=path.name,
                             body=tidy("\n".join(lines)), ts=m, url=str(path), meta={"width": w, "height": h})
        self.new_cursor = repr(mark)
