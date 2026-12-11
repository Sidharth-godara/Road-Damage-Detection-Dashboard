"""
privacy_blur.py - blurs people's faces and vehicle number plates in uploaded road photos.

It runs AFTER the damage detector (which sees the original photo), and only the blurred copy is
stored and shown. Uses OpenCV's built-in Haar cascade detectors: small and fast enough for the
free Render plan, with no extra model download.

Limits (also in the privacy policy): it finds clear, front-facing faces and most plates, but it
can miss small, side-on or blurry ones. Set RDD_BLUR=0 to switch it off (not recommended online).
"""
import ctypes
import os
import threading

import numpy as np
from PIL import Image, ImageFilter

ENABLED = os.environ.get("RDD_BLUR", "1") != "0"
MAX_SIDE = 800  # detect on a smaller copy: memory use grows with picture size (512 MB plans); boxes are scaled back

_cascades = None
_lock = threading.Lock()  # one photo at a time: each run briefly needs ~130 MB


def release_memory():
    """Give freed memory back to the system (glibc), so short peaks don't add up on 512 MB servers."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _load():
    global _cascades
    if _cascades is None:
        try:
            import cv2
            cv2.setNumThreads(1)  # less memory; free hosts have a fraction of one CPU anyway
            base = cv2.data.haarcascades
            names = {"face": "haarcascade_frontalface_default.xml", "plate": "haarcascade_russian_plate_number.xml"}
            _cascades = {k: cv2.CascadeClassifier(os.path.join(base, f)) for k, f in names.items()}
            _cascades = {k: c for k, c in _cascades.items() if not c.empty()}
        except Exception:  # OpenCV missing (or a build without the cascades): blur is skipped
            _cascades = {}
    return _cascades


def available():
    return ENABLED and bool(_load())


def find_regions(img):
    """Boxes [(x0, y0, x1, y1, kind)] of faces and plates in a PIL RGB image."""
    if not available():
        return []
    with _lock:
        try:
            return _find_regions(img)
        finally:
            release_memory()


def _find_regions(img):
    import cv2
    w, h = img.size
    scale = min(1.0, MAX_SIDE / max(w, h))
    small = img.resize((int(w * scale), int(h * scale))) if scale < 1 else img
    gray = cv2.equalizeHist(cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2GRAY))
    sw = gray.shape[1]
    min_face = max(24, sw // 60)
    found = []
    c = _load()
    if "face" in c:
        for x, y, bw, bh in c["face"].detectMultiScale(gray, 1.15, 5, minSize=(min_face, min_face)):
            found.append((x, y, x + bw, y + bh, "face"))
    if "profile" in c:
        for flip in (False, True):
            g = cv2.flip(gray, 1) if flip else gray
            for x, y, bw, bh in c["profile"].detectMultiScale(g, 1.15, 6, minSize=(min_face, min_face)):
                if flip:
                    x = sw - x - bw
                found.append((x, y, x + bw, y + bh, "face"))
    if "plate" in c:
        plain = cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2GRAY)
        for x, y, bw, bh in c["plate"].detectMultiScale(plain, 1.1, 3, minSize=(max(40, sw // 40), max(12, sw // 140))):
            found.append((x, y, x + bw, y + bh, "plate"))
    return [(int(x0 / scale), int(y0 / scale), int(x1 / scale), int(y1 / scale), k) for x0, y0, x1, y1, k in found]


def blur(img):
    """Returns (blurred copy of the PIL image, number of regions blurred)."""
    regions = find_regions(img)
    if not regions:
        return img, 0
    out = img.copy()
    w, h = img.size
    for x0, y0, x1, y1, _ in regions:
        pad_x, pad_y = int((x1 - x0) * 0.2), int((y1 - y0) * 0.2)
        box = (max(0, x0 - pad_x), max(0, y0 - pad_y), min(w, x1 + pad_x), min(h, y1 + pad_y))
        patch = out.crop(box)
        # pixelate then blur: cannot be undone, unlike a light blur
        small = patch.resize((max(1, patch.width // 12), max(1, patch.height // 12)), Image.BILINEAR)
        patch = small.resize(patch.size, Image.NEAREST).filter(ImageFilter.GaussianBlur(max(4, patch.width // 10)))
        out.paste(patch, box)
    return out, len(regions)
