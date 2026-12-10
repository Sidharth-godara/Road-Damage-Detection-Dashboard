"""
import_kaggle_dataset.py - load real images from the Kaggle road-damage dataset
(MWPD + RDD_INDIA_JAPAN, or any RDD2022 / Roboflow export) into the dashboard.

Steps it performs (report section 5.3 / 7.1):
  1. Walk the dataset folder and find images with labels
     (YOLO .txt labels + data.yaml, or Pascal-VOC .xml annotations).
  2. Prefer Indian images (file names containing "India") when present.
  3. Map dataset labels to dashboard categories (D00, D10, D20, D40, pothole ...).
  4. Assign severity from the size of the largest damage box.
  5. Add a sample Bengaluru coordinate and timestamp.
  6. Copy a resized copy of each image to static/images/dataset/ and store the record.

Usage:
    python scripts/import_kaggle_dataset.py --dataset-dir "C:/datasets/mwpd-rdd-india-japan" --limit 300 --replace
"""
import argparse
import hashlib
import os
import random
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image  # noqa: E402

import database as db  # noqa: E402
from detector import normalize_label, severity_from_box  # noqa: E402

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp"}
OUT_DIR = os.path.join(ROOT, "static", "images", "dataset")


def read_class_names(dataset_dir):
    """Class names from data.yaml / classes.txt (no PyYAML needed)."""
    for dirpath, _, files in os.walk(dataset_dir):
        for f in files:
            p = os.path.join(dirpath, f)
            if f in ("data.yaml", "data.yml"):
                text = open(p, encoding="utf-8", errors="ignore").read()
                m = re.search(r"names\s*:\s*\[(.*?)\]", text, re.S)
                if m:
                    return [s.strip().strip("'\"") for s in m.group(1).split(",") if s.strip()]
                m = re.search(r"names\s*:\s*\n((?:\s+.*\n?)+)", text)
                if m:
                    names = {}
                    for line in m.group(1).splitlines():
                        mm = re.match(r"\s*(\d+)\s*:\s*(.+)", line)
                        if mm:
                            names[int(mm.group(1))] = mm.group(2).strip().strip("'\"")
                        elif line.strip().startswith("-"):
                            names[len(names)] = line.strip()[1:].strip().strip("'\"")
                    if names:
                        return [names[k] for k in sorted(names)]
            if f == "classes.txt":
                return [l.strip() for l in open(p, encoding="utf-8") if l.strip()]
    return None


def find_label(img_path):
    stem, _ = os.path.splitext(img_path)
    candidates = [stem + ".txt", stem + ".xml"]
    parts = img_path.replace("\\", "/").split("/")
    for i, part in enumerate(parts):
        if part.lower() == "images":
            base = "/".join(parts[:i] + ["labels"] + parts[i + 1:])
            candidates.append(os.path.splitext(base)[0] + ".txt")
            base = "/".join(parts[:i] + ["annotations", "xmls"] + parts[i + 1:])
            candidates.append(os.path.splitext(base)[0] + ".xml")
            base = "/".join(parts[:i] + ["annotations"] + parts[i + 1:])
            candidates.append(os.path.splitext(base)[0] + ".xml")
    return next((c for c in candidates if os.path.exists(c)), None)


def parse_boxes(label_path, class_names):
    """Return [(damage_type, area_fraction)]."""
    out = []
    if label_path.endswith(".txt"):
        for line in open(label_path, encoding="utf-8", errors="ignore"):
            p = line.split()
            if len(p) < 5:
                continue
            cls = int(float(p[0]))
            name = class_names[cls] if class_names and cls < len(class_names) else str(cls)
            dtype = normalize_label(name)
            if dtype:
                if len(p) == 5:
                    frac = float(p[3]) * float(p[4])
                else:  # segmentation polygon -> bbox
                    xs, ys = [float(v) for v in p[1::2]], [float(v) for v in p[2::2]]
                    frac = (max(xs) - min(xs)) * (max(ys) - min(ys))
                out.append((dtype, frac))
    else:
        root = ET.parse(label_path).getroot()
        size = root.find("size")
        w = float(size.findtext("width") or 1) if size is not None else 1
        h = float(size.findtext("height") or 1) if size is not None else 1
        for obj in root.iter("object"):
            dtype = normalize_label(obj.findtext("name") or "")
            bb = obj.find("bndbox")
            if dtype and bb is not None:
                bw = float(bb.findtext("xmax")) - float(bb.findtext("xmin"))
                bh = float(bb.findtext("ymax")) - float(bb.findtext("ymin"))
                out.append((dtype, max(0.0, bw * bh / (w * h))))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset-dir", required=True)
    ap.add_argument("--limit", type=int, default=300, help="number of images to import")
    ap.add_argument("--replace", action="store_true", help="delete existing 'dataset' records first")
    ap.add_argument("--all-countries", action="store_true", help="do not prefer India images")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    db.init_db()
    class_names = read_class_names(args.dataset_dir)
    print("class names:", class_names or "(none found - using numeric ids / xml names)")

    images = [os.path.join(dp, f) for dp, _, fs in os.walk(args.dataset_dir)
              for f in fs if os.path.splitext(f)[1].lower() in IMG_EXT]
    india = [p for p in images if "india" in p.lower()]
    if india and not args.all_countries:
        print(f"{len(india)} India images found - using those")
        images = india
    rng = random.Random(args.seed)
    rng.shuffle(images)

    if args.replace:
        with db.get_conn() as conn:
            n = conn.execute("DELETE FROM road_events WHERE data_source = 'dataset'").rowcount
        print(f"removed {n} old dataset records")

    os.makedirs(OUT_DIR, exist_ok=True)
    areas = list(db.BENGALURU_AREAS)
    now = datetime.now()
    added = skipped = 0
    for img_path in images:
        if added >= args.limit:
            break
        label = find_label(img_path)
        boxes = parse_boxes(label, class_names) if label else []
        if not boxes:
            skipped += 1
            continue
        dtype, frac = max(boxes, key=lambda b: b[1])  # largest damage decides the record
        name = os.path.basename(img_path)
        tag = hashlib.md5(img_path.encode()).hexdigest()[:6]
        out_name = f"{os.path.splitext(name)[0]}_{tag}.jpg"
        try:
            im = Image.open(img_path).convert("RGB")
            im.thumbnail((800, 800))
            im.save(os.path.join(OUT_DIR, out_name), quality=85)
        except Exception as exc:
            print("skip unreadable", name, exc)
            skipped += 1
            continue
        area = rng.choice(areas)
        lat0, lon0 = db.BENGALURU_AREAS[area]
        db.insert_event({
            "image_name": name,
            "latitude": round(lat0 + rng.gauss(0, 0.006), 6),
            "longitude": round(lon0 + rng.gauss(0, 0.006), 6),
            "damage_type": dtype,
            "severity": severity_from_box(dtype, frac),
            "confidence": 1.0,  # ground-truth annotation, not a model prediction
            "timestamp": (now - timedelta(days=rng.uniform(0, 90))).strftime("%Y-%m-%d %H:%M:%S"),
            "image_path": f"images/dataset/{out_name}",
            "data_source": "dataset",
            "area": area,
            "notes": f"Dataset label ({len(boxes)} box(es)); sample coordinate, not the original image location",
        }, merge_duplicates=False)
        added += 1
    print(f"imported {added} records ({skipped} images skipped: no usable label)")


if __name__ == "__main__":
    main()
