"""
sample_data.py - built-in demo data so the dashboard works without the Kaggle download.

* Draws synthetic top-down road images (asphalt texture + pothole / crack /
  manhole / speed bump / rough patch). Every image is stamped "SYNTHETIC SAMPLE"
  so it is never confused with real dataset photos.
* Seeds the database with ~140 records at sample Bengaluru coordinates.

Real dataset images can replace these with scripts/import_kaggle_dataset.py.
"""
import math
import os
import random
from datetime import datetime, timedelta

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import database as db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_DIR = os.path.join(BASE_DIR, "static", "images", "samples")
IMAGES_PER_TYPE = 3
W, H = 640, 480


# --------------------------------------------------------------------------
# Synthetic road images
# --------------------------------------------------------------------------
def _asphalt(rng):
    base = rng.randint(95, 125)
    noise = np.random.default_rng(rng.randint(0, 10**6)).normal(0, 9, (H, W))
    a = np.clip(base + noise, 0, 255)
    img = Image.fromarray(a.astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)).convert("RGB")
    d = ImageDraw.Draw(img)
    for _ in range(900):  # aggregate stones
        x, y = rng.randint(0, W), rng.randint(0, H)
        c = base + rng.randint(-25, 30)
        d.point((x, y), fill=(c, c, c))
    # lane marking on one side
    x = rng.choice([40, W - 60])
    for y in range(0, H, 120):
        d.rectangle([x, y, x + 14, y + 70], fill=(225, 225, 215))
    return img


def _random_walk(rng, start, direction, steps, step_len, wobble):
    pts = [start]
    ang = direction
    x, y = start
    for _ in range(steps):
        ang += rng.uniform(-wobble, wobble)
        x += math.cos(ang) * step_len
        y += math.sin(ang) * step_len
        pts.append((x, y))
    return pts


def _bbox(pts, pad=6):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [max(0, min(xs) - pad), max(0, min(ys) - pad), min(W, max(xs) + pad), min(H, max(ys) + pad)]


def draw_damage(img, dtype, rng):
    """Draw one damage of the given type; returns its bounding box."""
    d = ImageDraw.Draw(img)
    cx, cy = rng.randint(200, 440), rng.randint(150, 330)
    if dtype == "Pothole":
        r = rng.randint(45, 95)
        pts = [(cx + math.cos(t) * r * rng.uniform(0.7, 1.15), cy + math.sin(t) * r * rng.uniform(0.55, 0.9))
               for t in np.linspace(0, 2 * math.pi, 18, endpoint=False)]
        d.polygon(pts, fill=(58, 54, 50))
        inner = [((x - cx) * 0.7 + cx, (y - cy) * 0.7 + cy) for x, y in pts]
        d.polygon(inner, fill=(38, 36, 34))
        if rng.random() < 0.5:  # muddy water
            wat = [((x - cx) * 0.4 + cx, (y - cy) * 0.4 + cy + 5) for x, y in pts]
            d.polygon(wat, fill=(70, 62, 48))
        return _bbox(pts)
    if dtype in ("Longitudinal Crack", "Transverse Crack"):
        if dtype == "Longitudinal Crack":
            pts = _random_walk(rng, (cx, 20), math.pi / 2, 44, 10, 0.35)
        else:
            pts = _random_walk(rng, (30, cy), 0, 58, 10, 0.35)
        d.line(pts, fill=(32, 32, 32), width=rng.randint(3, 5), joint="curve")
        for i in range(0, len(pts) - 6, 12):  # small branches
            br = _random_walk(rng, pts[i], rng.uniform(0, 2 * math.pi), 5, 8, 0.5)
            d.line(br, fill=(45, 45, 45), width=2)
        return _bbox(pts)
    if dtype == "Alligator Crack":
        size = rng.randint(130, 190)
        x0, y0 = cx - size // 2, cy - size // 2
        all_pts = []
        for gx in range(x0, x0 + size, 32):
            for gy in range(y0, y0 + size, 32):
                cell = [(gx + rng.randint(-6, 6), gy + rng.randint(-6, 6)),
                        (gx + 32 + rng.randint(-6, 6), gy + rng.randint(-6, 6)),
                        (gx + 32 + rng.randint(-6, 6), gy + 32 + rng.randint(-6, 6)),
                        (gx + rng.randint(-6, 6), gy + 32 + rng.randint(-6, 6))]
                d.line(cell + [cell[0]], fill=(35, 35, 35), width=3)
                all_pts += cell
        return _bbox(all_pts)
    if dtype == "Damaged Manhole":
        r = rng.randint(60, 80)
        d.ellipse([cx - r - 10, cy - r - 10, cx + r + 10, cy + r + 10], fill=(45, 45, 45))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(105, 100, 92))
        for k in range(-r, r, 14):
            d.line([(cx + k, cy - r + 8), (cx + k, cy + r - 8)], fill=(80, 76, 70), width=3)
        d.pieslice([cx - r, cy - r, cx + r, cy + r], rng.randint(0, 300), rng.randint(320, 400), fill=(30, 30, 30))
        return [cx - r - 12, cy - r - 12, cx + r + 12, cy + r + 12]
    if dtype == "Broken Speed Bump":
        y0 = cy - 35
        for x in range(0, W, 50):
            if rng.random() < 0.25:
                d.rectangle([x, y0, x + 50, y0 + 70], fill=(60, 58, 55))  # broken chunk
                continue
            col = (230, 190, 30) if (x // 50) % 2 == 0 else (30, 30, 30)
            d.rectangle([x, y0, x + 50, y0 + 70], fill=col)
        return [0, y0 - 4, W, y0 + 74]
    if dtype == "Rough Road":
        pts = []
        for _ in range(26):
            px, py = cx + rng.randint(-150, 150), cy + rng.randint(-110, 110)
            r = rng.randint(8, 22)
            c = rng.randint(55, 85)
            d.ellipse([px - r, py - r * 0.7, px + r, py + r * 0.7], fill=(c, c - 3, c - 6))
            pts += [(px - r, py - r), (px + r, py + r)]
        return _bbox(pts)
    raise ValueError(dtype)


def _stamp(img):
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=14)
    except TypeError:
        font = ImageFont.load_default()
    # light text, no dark box, so the stamp is never mistaken for damage
    d.text((8, H - 20), "SYNTHETIC SAMPLE", fill=(235, 235, 235), font=font)


def make_synthetic_image(dtype, seed):
    rng = random.Random(seed)
    img = _asphalt(rng)
    box = draw_damage(img, dtype, rng)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    _stamp(img)
    return img, box


def make_clean_road_image(seed):
    """A road photo with NO damage - upload it at a hazard's spot to demo AI repair verification."""
    rng = random.Random(seed)
    img = _asphalt(rng).filter(ImageFilter.GaussianBlur(0.6))
    _stamp(img)
    return img


def generate_images(out_dir=SAMPLE_DIR):
    os.makedirs(out_dir, exist_ok=True)
    for k in range(2):
        path = os.path.join(out_dir, f"repaired_road_{k + 1}.jpg")
        if not os.path.exists(path):
            make_clean_road_image(seed=500 + k).save(path, quality=85)
    files = {}
    for ti, dtype in enumerate(db.DAMAGE_TYPES):
        slug = dtype.lower().replace(" ", "_")
        files[dtype] = []
        for k in range(IMAGES_PER_TYPE):
            name = f"{slug}_{k + 1}.jpg"
            path = os.path.join(out_dir, name)
            if not os.path.exists(path):
                img, _ = make_synthetic_image(dtype, seed=ti * 100 + k)
                img.save(path, quality=85)
            files[dtype].append(name)
    return files


# --------------------------------------------------------------------------
# Seed records
# --------------------------------------------------------------------------
TYPE_WEIGHTS = {"Pothole": 34, "Longitudinal Crack": 20, "Transverse Crack": 14,
                "Alligator Crack": 12, "Damaged Manhole": 8, "Broken Speed Bump": 6, "Rough Road": 6}
# Some areas get more hazards so clusters / hotspots are visible in the demo.
AREA_WEIGHTS = {"Silk Board": 3, "Marathahalli": 3, "KR Puram": 3, "Bellandur": 2.5, "Hebbal": 2,
                "Electronic City": 2, "Whitefield": 2}


def seed_database(n=140, seed=42):
    rng = random.Random(seed)
    files = generate_images()
    areas = list(db.BENGALURU_AREAS)
    area_w = [AREA_WEIGHTS.get(a, 1) for a in areas]
    types = list(TYPE_WEIGHTS)
    type_w = list(TYPE_WEIGHTS.values())
    now = datetime.now().replace(microsecond=0)
    for i in range(n):
        area = rng.choices(areas, area_w)[0]
        lat0, lon0 = db.BENGALURU_AREAS[area]
        dtype = rng.choices(types, type_w)[0]
        sev = rng.choices(db.SEVERITIES, [3, 4, 3] if dtype != "Pothole" else [2, 4, 5])[0]
        img_name = rng.choice(files[dtype])
        has_image = rng.random() > 0.06  # a few records without image (test case TC10)
        ts = now - timedelta(days=rng.uniform(0, 90), hours=rng.uniform(0, 24))
        status = rng.choices(db.STATUSES, [70, 15, 15])[0]
        repaired_at = (ts + timedelta(days=rng.uniform(3, 20))) if status == "Repaired" else None
        if repaired_at and repaired_at > now:
            repaired_at = now
        ev, _ = db.insert_event({
            "image_name": f"{dtype.split()[0].lower()}_{i + 1:04d}.jpg",
            "latitude": round(lat0 + rng.gauss(0, 0.006), 6),
            "longitude": round(lon0 + rng.gauss(0, 0.006), 6),
            "damage_type": dtype,
            "severity": sev,
            "confidence": round(rng.uniform(0.55, 0.97), 2),
            "timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "image_path": f"images/samples/{img_name}" if has_image else None,
            "data_source": "dataset",
            "area": area,
            "status": status,
            "report_count": rng.choices([1, 2, 3, 4], [70, 18, 8, 4])[0],
            "notes": "Sample coordinate (prototype location, not the original image location)",
        }, merge_duplicates=False)
        if repaired_at:
            ev_id = ev["id"]
            with db.get_conn() as conn:
                conn.execute("UPDATE road_events SET repaired_at = ?, repair_method = ? WHERE id = ?",
                             (repaired_at.strftime("%Y-%m-%d %H:%M:%S"),
                              "Field inspection (sample data)", ev_id))


def sample_data_enabled():
    """Fake demo records: on by default on your own computer, off online. Override with RDD_SAMPLE_DATA=1 or 0."""
    v = os.environ.get("RDD_SAMPLE_DATA")
    if v is not None:
        return v.strip() not in ("0", "false", "no", "")
    return not (os.environ.get("SPACE_ID") or os.environ.get("RDD_ONLINE"))


def ensure_sample_data():
    """Create the DB and seed it on first run (only when sample data is switched on)."""
    db.init_db()
    if db.count_events() == 0 and sample_data_enabled():
        seed_database()
        return True
    generate_images()
    return False


if __name__ == "__main__":
    ensure_sample_data()
    print("records:", db.count_events())
