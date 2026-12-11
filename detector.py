"""
detector.py - road-damage detection on an uploaded image.

Engines, chosen automatically (first one that is available):

1. YOLO (real trained model) - used when the `ultralytics` package is
   installed AND a weights file exists at models/road_damage.pt
   (train one with scripts/train_yolo.py on the Kaggle dataset).

1b. The same YOLO model as ONNX (models/road_damage.onnx, made by
   scripts/export_onnx.py). Runs with the small `onnxruntime` package, no
   PyTorch, so it fits on free 512 MB hosts. Same weights, same results.

2. Classical computer-vision fallback - needs only NumPy and Pillow, so the
   upload feature works on any laptop with no training. It finds regions
   that are much darker than the surrounding road surface and classifies
   them by shape (compact blob = pothole, thin/elongated = crack). It is a
   rule-based demo, NOT a trained model, and the UI labels it as such.

Both engines return the same structure:
    {"engine": str, "detections": [ {damage_type, confidence, severity, bbox:[x0,y0,x1,y1]} ],
     "width": int, "height": int}
"""
import os
import threading
from collections import deque

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

try:  # iPhone photos (.heic) - optional package `pillow-heif`
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIC_SUPPORTED = True
except Exception:
    HEIC_SUPPORTED = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.environ.get("RDD_MODEL_PATH", os.path.join(BASE_DIR, "models", "road_damage.pt"))
ONNX_PATH = os.environ.get("RDD_ONNX_PATH", os.path.join(BASE_DIR, "models", "road_damage.onnx"))
DETECTOR_MODE = os.environ.get("RDD_DETECTOR", "auto")  # auto | yolo | heuristic

SEVERITY_COLORS = {"Low": (34, 160, 70), "Medium": (240, 150, 20), "High": (215, 40, 40)}


# --------------------------------------------------------------------------
# Label mapping (dataset class names -> dashboard categories)
# --------------------------------------------------------------------------
def normalize_label(name):
    """Map RDD / MWPD / Roboflow style class names to the dashboard categories."""
    n = str(name).strip().lower().replace("_", " ").replace("-", " ")
    if n.startswith("d00") or "longitudinal" in n or n in ("long crack", "linear crack"):
        return "Longitudinal Crack"
    if n.startswith("d10") or "transverse" in n or "lateral" in n:
        return "Transverse Crack"
    if n.startswith("d20") or "alligator" in n or "fatigue" in n:
        return "Alligator Crack"
    if n.startswith("d40") or "pothole" in n or "pot hole" in n:
        return "Pothole"
    if n.startswith(("d01", "d11", "d43", "d44")):
        return None  # construction joints and faded road markings are not damage we map
    if "manhole" in n or n.startswith("d50"):
        return "Damaged Manhole"
    if "bump" in n or "speed breaker" in n or "hump" in n:
        return "Broken Speed Bump"
    if "rough" in n or "patch" in n or "ravel" in n:
        return "Rough Road"
    if "crack" in n:
        return "Longitudinal Crack"
    return None


def severity_from_box(damage_type, area_frac):
    """Severity from the size of the damage relative to the image."""
    if damage_type == "Pothole":
        hi, mid = 0.05, 0.012
    elif damage_type in ("Alligator Crack", "Rough Road"):
        hi, mid = 0.12, 0.04
    else:
        hi, mid = 0.10, 0.03
    if area_frac >= hi:
        return "High"
    if area_frac >= mid:
        return "Medium"
    return "Low"


# --------------------------------------------------------------------------
# Engine 1: YOLO
# --------------------------------------------------------------------------
_yolo_model = None
_yolo_error = None


def _load_yolo():
    global _yolo_model, _yolo_error
    if _yolo_model is not None or _yolo_error is not None:
        return _yolo_model
    if not os.path.exists(MODEL_PATH):
        _yolo_error = f"no weights at {os.path.relpath(MODEL_PATH, BASE_DIR)}"
        return None
    try:
        from ultralytics import YOLO  # optional dependency
        _yolo_model = YOLO(MODEL_PATH)
    except Exception as exc:  # ImportError or bad weights
        _yolo_error = f"YOLO unavailable: {exc.__class__.__name__}: {exc}"
    return _yolo_model


# Same thresholds for the .pt and ONNX engines (ultralytics' defaults change between versions)
CONF, IOU, MAX_DET = 0.25, 0.5, 300


def _detect_yolo(model, img, conf=CONF):
    res = model.predict(source=np.asarray(img)[:, :, ::-1].copy(), conf=conf, iou=IOU, max_det=MAX_DET,
                        verbose=False)[0]
    w, h = img.size
    out = []
    names = res.names
    for box, cls, score in zip(res.boxes.xyxy.tolist(), res.boxes.cls.tolist(), res.boxes.conf.tolist()):
        dtype = normalize_label(names[int(cls)])
        if not dtype:
            continue
        x0, y0, x1, y1 = box
        frac = (x1 - x0) * (y1 - y0) / float(w * h)
        out.append({"damage_type": dtype, "confidence": round(float(score), 3),
                    "severity": severity_from_box(dtype, frac),
                    "bbox": [int(x0), int(y0), int(x1), int(y1)]})
    return out


# --------------------------------------------------------------------------
# Engine 1b: the same YOLO model exported to ONNX (onnxruntime, no PyTorch)
# --------------------------------------------------------------------------
_onnx = None
_onnx_error = None


def _release_memory():
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)  # give freed memory back to the system (Linux)
    except Exception:
        pass


class _OnnxYolo:
    """Runs a YOLOv8/YOLO11 ONNX export with the same pre/post-processing as ultralytics' predict()."""

    def __init__(self, path):
        import ast
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2  # free hosts have a fraction of one CPU
        # Free hosts have 512 MB: don't keep a growing memory pool between photos of different sizes
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        self.session = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])
        meta = self.session.get_modelmeta().custom_metadata_map
        self.names = {int(k): v for k, v in ast.literal_eval(meta.get("names", "{}")).items()}
        size = ast.literal_eval(meta.get("imgsz", "[640, 640]"))
        self.imgsz = (size, size) if isinstance(size, int) else tuple(size)  # (h, w)
        self.stride = int(meta.get("stride", 32))
        self.end2end = meta.get("end2end", "False") == "True"
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.dynamic = not all(isinstance(d, int) for d in inp.shape[2:])
        self.lock = threading.Lock()  # one photo at a time keeps memory low on small servers

    def _letterbox(self, a):
        h0, w0 = a.shape[:2]
        th, tw = self.imgsz
        r = min(th / h0, tw / w0)
        nw, nh = int(round(w0 * r)), int(round(h0 * r))
        dw, dh = tw - nw, th - nh
        if self.dynamic:  # same "minimum rectangle" padding that predict() uses for .pt models
            dw, dh = dw % self.stride, dh % self.stride
        dw, dh = dw / 2, dh / 2
        if (nw, nh) != (w0, h0):
            try:
                import cv2
                a = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_LINEAR)
            except ImportError:
                a = np.asarray(Image.fromarray(a).resize((nw, nh), Image.BILINEAR))
        top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
        left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
        a = np.pad(a, ((top, bottom), (left, right), (0, 0)), constant_values=114)
        return a, r, left, top

    @staticmethod
    def _nms(boxes, scores, iou):
        order = scores.argsort()[::-1]
        keep = []
        while order.size:
            i = order[0]
            keep.append(i)
            xx0 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
            yy0 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
            xx1 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
            yy1 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
            inter = np.clip(xx1 - xx0, 0, None) * np.clip(yy1 - yy0, 0, None)
            area = lambda b: (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])  # noqa: E731
            ious = inter / (area(boxes[i]) + area(boxes[order[1:]]) - inter + 1e-9)
            order = order[1:][ious <= iou]
        return np.array(keep, dtype=int)

    def predict(self, img, conf=CONF, iou=IOU, max_det=MAX_DET):
        """Returns a list of (class name, score, [x0, y0, x1, y1]) in original image pixels."""
        a = np.asarray(img, dtype=np.uint8)
        h0, w0 = a.shape[:2]
        lb, r, left, top = self._letterbox(a)
        x = (lb.transpose(2, 0, 1)[None].astype(np.float32) / 255.0)
        with self.lock:
            out = self.session.run(None, {self.input_name: np.ascontiguousarray(x)})[0][0]
            _release_memory()
        if self.end2end:  # (N, 6): x0, y0, x1, y1, score, class - NMS already done in the model
            out = out[out[:, 4] > conf][:max_det]
            boxes, scores, cls = out[:, :4].copy(), out[:, 4], out[:, 5].astype(int)
        else:  # (4 + classes, N): cx, cy, w, h, class scores
            out = out.T
            cls_scores = out[:, 4:]
            cls = cls_scores.argmax(1)
            scores = cls_scores[np.arange(len(cls)), cls]
            m = scores > conf
            out, cls, scores = out[m], cls[m], scores[m]
            boxes = np.empty((len(out), 4), dtype=np.float32)
            boxes[:, 0] = out[:, 0] - out[:, 2] / 2
            boxes[:, 1] = out[:, 1] - out[:, 3] / 2
            boxes[:, 2] = out[:, 0] + out[:, 2] / 2
            boxes[:, 3] = out[:, 1] + out[:, 3] / 2
            if len(boxes):
                order = scores.argsort()[::-1][:30000]
                boxes, scores, cls = boxes[order], scores[order], cls[order]
                keep = self._nms(boxes + cls[:, None] * 7680.0, scores, iou)[:max_det]
                boxes, scores, cls = boxes[keep], scores[keep], cls[keep]
        boxes[:, [0, 2]] = ((boxes[:, [0, 2]] - left) / r).clip(0, w0)
        boxes[:, [1, 3]] = ((boxes[:, [1, 3]] - top) / r).clip(0, h0)
        return [(self.names.get(int(c), str(c)), float(s), b.tolist()) for b, s, c in zip(boxes, scores, cls)]


def _load_onnx():
    global _onnx, _onnx_error
    if _onnx is not None or _onnx_error is not None:
        return _onnx
    if not os.path.exists(ONNX_PATH):
        _onnx_error = f"no ONNX model at {os.path.relpath(ONNX_PATH, BASE_DIR)}"
        return None
    try:
        _onnx = _OnnxYolo(ONNX_PATH)
    except Exception as exc:  # onnxruntime missing or bad file
        _onnx_error = f"ONNX unavailable: {exc.__class__.__name__}: {exc}"
    return _onnx


def _detect_onnx(model, img, conf=CONF):
    w, h = img.size
    out = []
    for name, score, (x0, y0, x1, y1) in model.predict(img, conf=conf):
        dtype = normalize_label(name)
        if not dtype:
            continue
        frac = (x1 - x0) * (y1 - y0) / float(w * h)
        out.append({"damage_type": dtype, "confidence": round(score, 3),
                    "severity": severity_from_box(dtype, frac),
                    "bbox": [int(x0), int(y0), int(x1), int(y1)]})
    return out


# --------------------------------------------------------------------------
# Engine 2: classical CV fallback (NumPy + Pillow only)
# --------------------------------------------------------------------------
def _box_blur(a, k=3):
    pad = k // 2
    p = np.pad(a, pad, mode="edge")
    c = p.cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)))
    h, w = a.shape
    return (c[k:k + h, k:k + w] - c[:h, k:k + w] - c[k:k + h, :w] + c[:h, :w]) / (k * k)


def _components(mask):
    """8-connected components -> list of (pixel_count, x0, y0, x1, y1)."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    comps = []
    for y, x in zip(*np.nonzero(mask)):
        if seen[y, x]:
            continue
        q = deque([(y, x)])
        seen[y, x] = True
        cnt, x0, y0, x1, y1 = 0, x, y, x, y
        while q:
            cy, cx = q.popleft()
            cnt += 1
            x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
            for dy in (-1, 0, 1):
                ny = cy + dy
                if ny < 0 or ny >= h:
                    continue
                for dx in (-1, 0, 1):
                    nx = cx + dx
                    if 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        q.append((ny, nx))
        comps.append((cnt, x0, y0, x1, y1))
    return comps


def _merge_boxes(dets, gap):
    """Merge boxes of the same type that overlap or nearly touch (broken cracks)."""
    merged = True
    while merged:
        merged = False
        for i in range(len(dets)):
            for j in range(i + 1, len(dets)):
                a, b = dets[i], dets[j]
                if a["damage_type"] != b["damage_type"]:
                    continue
                ax0, ay0, ax1, ay1 = a["bbox"]
                bx0, by0, bx1, by1 = b["bbox"]
                if ax0 - gap <= bx1 and bx0 - gap <= ax1 and ay0 - gap <= by1 and by0 - gap <= ay1:
                    a["bbox"] = [min(ax0, bx0), min(ay0, by0), max(ax1, bx1), max(ay1, by1)]
                    a["confidence"] = max(a["confidence"], b["confidence"])
                    a["_px"] += b["_px"]
                    dets.pop(j)
                    merged = True
                    break
            if merged:
                break
    return dets


def _detect_heuristic(img):
    W0, H0 = img.size
    work_w = 320
    scale = W0 / float(work_w)
    small = img.convert("L").resize((work_w, max(1, int(H0 / scale))), Image.BILINEAR)
    a = np.asarray(small, dtype=np.float32)
    h, w = a.shape
    n = float(h * w)

    blur = _box_blur(a, 3)
    med = float(np.median(blur))
    mad = float(np.median(np.abs(blur - med))) * 1.4826 + 1e-6
    thresh = med - max(2.5 * mad, 28.0)
    mask = blur < thresh

    # Yellow/black speed-bump paint: find a horizontal band of yellow pixels.
    rgb = np.asarray(img.resize((w, h), Image.BILINEAR), dtype=np.int16)
    yellow = (rgb[..., 0] > 150) & (rgb[..., 1] > 120) & (rgb[..., 2] < 100) & (rgb[..., 0] - rgb[..., 2] > 80)
    bump_rows = None
    dets = []
    if yellow.mean() > 0.015:
        rows = np.nonzero(yellow.mean(axis=1) > 0.05)[0]
        if len(rows):
            y0, y1 = int(rows.min()), int(rows.max())
            cols = yellow[y0:y1 + 1].any(axis=0)
            painted = cols.mean()
            bump_rows = (y0 - 3, y1 + 3)
            dets.append({"damage_type": "Broken Speed Bump", "confidence": round(float(0.5 + 0.3 * min(1.0, yellow.mean() / 0.08)), 3),
                         "bbox": [0, max(0, y0 - 3), w, min(h, y1 + 4)], "_px": int(yellow.sum()),
                         "_sev": "High" if painted < 0.6 else "Medium"})

    blobs, cracks = [], []
    for cnt, x0, y0, x1, y1 in _components(mask):
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        thin = max(bw, bh) >= 4 * cnt / max(bw, bh)  # line-like piece (possible crack segment)
        if cnt < (0.0005 if thin else 0.0012) * n:
            continue  # noise / small stones
        box_frac = bw * bh / n
        if box_frac > 0.6:
            continue  # probably a big shadow, not damage
        if bump_rows and bump_rows[0] <= (y0 + y1) / 2 <= bump_rows[1]:
            continue  # black stripes of the speed bump
        fill = cnt / float(bw * bh)
        elong = max(bw, bh) / float(max(1, min(bw, bh)))
        region = blur[y0:y1 + 1, x0:x1 + 1][mask[y0:y1 + 1, x0:x1 + 1]]
        contrast = med - float(region.mean())
        conf = 0.35 + 0.45 * min(1.0, contrast / 90.0) + 0.1 * min(1.0, cnt / (0.02 * n))
        # Thickness separates potholes from cracks better than shape alone: in a real photo taken
        # at an angle, a pothole looks wide and flat (elongated) but it is still THICK, while a
        # crack stays a few pixels thick however long it is.
        thickness = cnt / float(max(bw, bh))
        is_blob = (fill >= 0.40 and elong <= 3.5) or (thickness >= 0.06 * min(w, h) and fill >= 0.38)
        d = {"damage_type": "Pothole" if is_blob else "Crack",
             "confidence": round(min(conf, 0.85), 3), "bbox": [x0, y0, x1 + 1, y1 + 1], "_px": cnt}
        (blobs if d["damage_type"] == "Pothole" else cracks).append(d)

    # Broken crack pieces are merged, then the crack type is decided by the final shape.
    for d in _merge_boxes(cracks, gap=10):
        x0, y0, x1, y1 = d["bbox"]
        bw, bh = x1 - x0, y1 - y0
        fill = d["_px"] / float(bw * bh)
        elong = max(bw, bh) / float(max(1, min(bw, bh)))
        if bw * bh / n > 0.05 and elong < 2.2 and fill > 0.08:
            d["damage_type"] = "Alligator Crack"
        elif bh >= bw:
            d["damage_type"] = "Longitudinal Crack"
        else:
            d["damage_type"] = "Transverse Crack"
        dets.append(d)

    # Many small dark patches close together = rough / patchy road surface.
    small = [b for b in blobs if (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]) / n < 0.012]
    if len(small) >= 4:
        xs0, ys0 = min(b["bbox"][0] for b in small), min(b["bbox"][1] for b in small)
        xs1, ys1 = max(b["bbox"][2] for b in small), max(b["bbox"][3] for b in small)
        dets.append({"damage_type": "Rough Road", "confidence": round(max(b["confidence"] for b in small) - 0.05, 3),
                     "bbox": [xs0, ys0, xs1, ys1], "_px": sum(b["_px"] for b in small)})
        blobs = [b for b in blobs if b not in small]
    dets += blobs

    dets.sort(key=lambda d: d["_px"], reverse=True)
    dets = dets[:8]
    for d in dets:
        x0, y0, x1, y1 = d["bbox"]
        d["severity"] = d.pop("_sev", None) or severity_from_box(d["damage_type"], (x1 - x0) * (y1 - y0) / n)
        d["bbox"] = [int(x0 * scale), int(y0 * scale), int(x1 * scale), int(y1 * scale)]
        d.pop("_px")
    return dets


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def engine_info():
    if DETECTOR_MODE != "heuristic":
        model = _load_yolo()
        if model is not None:
            return {"engine": "yolo", "label": f"YOLO model ({os.path.basename(MODEL_PATH)})",
                    "classes": list(model.names.values())}
        onnx = _load_onnx()
        if onnx is not None:
            return {"engine": "onnx", "label": f"YOLO model ({os.path.basename(ONNX_PATH)}, ONNX runtime)",
                    "classes": list(onnx.names.values())}
    return {"engine": "heuristic",
            "label": "Classical CV demo detector (rule-based, not trained)",
            "reason": "; ".join(e for e in (_yolo_error, _onnx_error) if e) or "heuristic mode selected"}


MAX_SIDE = 2048  # bigger photos are shrunk on load: YOLO works at 640 px anyway, and it saves memory


def load_image(path_or_file, max_side=MAX_SIDE):
    img = Image.open(path_or_file)
    if img.format == "JPEG":
        img.draft("RGB", (max_side, max_side))  # decode a 12-48 MP phone photo at a smaller size directly
    img = ImageOps.exif_transpose(img)  # respect phone rotation
    img = img.convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    return img


def detect(img):
    """Run detection on a PIL RGB image."""
    info = engine_info()
    if info["engine"] == "yolo":
        dets = _detect_yolo(_load_yolo(), img)
    elif info["engine"] == "onnx":
        dets = _detect_onnx(_load_onnx(), img)
    else:
        dets = _detect_heuristic(img)
    return {"engine": info["engine"], "engine_label": info["label"], "detections": dets,
            "width": img.size[0], "height": img.size[1]}


def annotate(img, detections, out_path):
    """Draw boxes and labels and save to out_path."""
    im = img.copy()
    draw = ImageDraw.Draw(im)
    lw = max(2, im.size[0] // 200)
    try:
        font = ImageFont.load_default(size=max(12, im.size[0] // 45))
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    for d in detections:
        color = SEVERITY_COLORS.get(d["severity"], (0, 120, 255))
        x0, y0, x1, y1 = d["bbox"]
        draw.rectangle([x0, y0, x1, y1], outline=color, width=lw)
        label = f"{d['damage_type']} {d['confidence']:.2f}"
        tb = draw.textbbox((x0, y0), label, font=font)
        ty = y0 - (tb[3] - tb[1]) - 6 if y0 > (tb[3] - tb[1]) + 6 else y1 + 2
        draw.rectangle([x0, ty, x0 + (tb[2] - tb[0]) + 8, ty + (tb[3] - tb[1]) + 6], fill=color)
        draw.text((x0 + 4, ty + 1), label, fill=(255, 255, 255), font=font)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    im.save(out_path, quality=90)
    return out_path


def _num(v):
    """EXIF numbers can be IFDRational, floats, or (numerator, denominator) pairs."""
    if isinstance(v, (tuple, list)) and len(v) == 2 and all(isinstance(x, int) for x in v):
        return v[0] / v[1] if v[1] else 0.0
    return float(v)


def _deg(v):
    """Degrees/minutes/seconds (or a single decimal value) -> decimal degrees."""
    if isinstance(v, (tuple, list)) and len(v) in (1, 2, 3) and not (
            len(v) == 2 and all(isinstance(x, int) for x in v)):
        parts = [_num(x) for x in v] + [0.0, 0.0]
        return parts[0] + parts[1] / 60.0 + parts[2] / 3600.0
    return _num(v)


def _ref(v):
    if isinstance(v, bytes):
        v = v.decode(errors="ignore")
    return str(v or "").strip().upper()[:1]


def read_exif_gps(img_file):
    """
    Read the GPS position a phone camera stores inside the photo (EXIF).
    Returns {"lat", "lon", "accuracy_m", "taken_at"} or None when the photo has no GPS.

    Note: many phone *browsers* and chat apps (WhatsApp, Instagram) strip GPS from photos
    when uploading, for privacy. Then the dashboard falls back to the device location.
    """
    try:
        img = Image.open(img_file)
        exif = img.getexif()
        gps = exif.get_ifd(0x8825) if hasattr(exif, "get_ifd") else None
        if not gps and hasattr(img, "_getexif"):  # older JPEG path
            gps = (img._getexif() or {}).get(0x8825)
        if not gps or 2 not in gps or 4 not in gps:
            return None
        lat, lon = _deg(gps[2]), _deg(gps[4])
        if _ref(gps.get(1)) == "S":
            lat = -lat
        if _ref(gps.get(3)) == "W":
            lon = -lon
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
            return None
        acc = gps.get(31)  # GPSHPositioningError, metres (not every phone writes it)
        taken = exif.get_ifd(0x8769).get(36867) if hasattr(exif, "get_ifd") else None
        return {"lat": round(lat, 7), "lon": round(lon, 7),
                "accuracy_m": round(_num(acc), 1) if acc is not None else None,
                "taken_at": str(taken) if taken else None}
    except Exception:
        return None
