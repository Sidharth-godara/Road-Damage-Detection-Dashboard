"""
train_yolo.py - train a YOLO road-damage detector and plug it into the dashboard.

Requires the optional packages:  pip install -r requirements-yolo.txt
A GPU (or Google Colab) is strongly recommended for real training.

Real training on the Kaggle dataset. Point it at the unzipped folder; it finds a data.yaml
(YOLO format) or converts Pascal-VOC .xml annotations (RDD2020 / RDD2022 style) automatically:
    python scripts/train_yolo.py --dataset-dir "C:/datasets/mwpd-rdd-india-japan" --epochs 60
or give the data.yaml directly:
    python scripts/train_yolo.py --data "C:/datasets/mwpd-rdd-india-japan/data.yaml" --epochs 60

No GPU? Use notebooks/train_on_colab.ipynb (free Google Colab GPU, about 1 hour).

Quick pipeline check without any download (tiny synthetic dataset, a few epochs;
the resulting model is only a smoke test, not useful on real photos):
    python scripts/train_yolo.py --synthetic-demo

When training finishes, the best weights are copied to models/road_damage.pt and
the dashboard uses YOLO automatically on the next start.
"""
import argparse
import os
import random
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import database as db  # noqa: E402

MODEL_OUT = os.path.join(ROOT, "models", "road_damage.pt")


def make_synthetic_dataset(out_dir, n_train=140, n_val=35):
    """Write a YOLO-format dataset of synthetic road images (uses sample_data drawing code)."""
    from sample_data import H, W, make_synthetic_image
    names = db.DAMAGE_TYPES
    for split, n in (("train", n_train), ("val", n_val)):
        os.makedirs(os.path.join(out_dir, "images", split), exist_ok=True)
        os.makedirs(os.path.join(out_dir, "labels", split), exist_ok=True)
        for i in range(n):
            cls = i % len(names)
            img, (x0, y0, x1, y1) = make_synthetic_image(names[cls], seed=10_000 + i + (0 if split == "train" else 5000))
            stem = f"{split}_{i:04d}"
            img.save(os.path.join(out_dir, "images", split, stem + ".jpg"), quality=85)
            cx, cy = (x0 + x1) / 2 / W, (y0 + y1) / 2 / H
            with open(os.path.join(out_dir, "labels", split, stem + ".txt"), "w") as f:
                f.write(f"{cls} {cx:.5f} {cy:.5f} {(x1 - x0) / W:.5f} {(y1 - y0) / H:.5f}\n")
    yaml_path = os.path.join(out_dir, "data.yaml")
    with open(yaml_path, "w") as f:
        f.write(f"path: {os.path.abspath(out_dir)}\ntrain: images/train\nval: images/val\n")
        f.write("names:\n" + "".join(f"  {i}: {n}\n" for i, n in enumerate(names)))
    return yaml_path


def find_data_yaml(dataset_dir):
    for dp, _, files in os.walk(dataset_dir):
        for f in files:
            if f in ("data.yaml", "data.yml"):
                return os.path.join(dp, f)
    return None


IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp")


def _yaml_names(path):
    """Class names from a YOLO data.yaml (list or {id: name} dict)."""
    try:
        import yaml
        names = (yaml.safe_load(open(path, encoding="utf-8", errors="ignore")) or {}).get("names")
    except Exception:
        return None
    if isinstance(names, dict):
        return [names[k] for k in sorted(names)]
    return names if isinstance(names, list) else None


def _names_for(img_path, dataset_dir, cache):
    """Class names from the nearest *.yaml above the image (datasets may contain several)."""
    d = os.path.dirname(img_path)
    root = os.path.abspath(dataset_dir)
    while True:
        if d not in cache:
            found = None
            try:
                for f in sorted(os.listdir(d)):
                    if f.lower().endswith((".yaml", ".yml")):
                        found = _yaml_names(os.path.join(d, f))
                        if found:
                            break
            except OSError:
                pass
            cache[d] = found
        if cache[d]:
            return cache[d]
        if os.path.abspath(d) == root or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


# When a YOLO dataset ships WITHOUT a data.yaml, class ids are mapped with the usual RDD orders.
DEFAULT_ID_NAMES = {
    4: ["D00", "D10", "D20", "D40"],                          # RDD2022 4-class YOLO exports
    5: ["D00", "D10", "D20", "D40", "pothole"],               # RDD + an extra pothole set (e.g. MWPD)
    9: ["D00", "D01", "D10", "D11", "D20", "D40", "D43", "D44", "D50"],  # RDD2020 full list
}


def _label_files(dataset_dir):
    for dp, _, files in os.walk(dataset_dir):
        for f in files:
            if f.endswith(".txt") and f != "classes.txt":
                yield os.path.join(dp, f)


def build_unified_dataset(dataset_dir, out_dir, val_fraction=0.15, india_only=False, class_names=None):
    """
    Turn any common road-damage layout into ONE clean YOLO dataset with the dashboard's 7 classes:
      * YOLO folders (images/ + labels/, Roboflow train/valid/test, several sub-datasets with
        different class lists) - labels are re-mapped by class NAME, so D40 / pothole / Pothole all agree;
      * Pascal-VOC .xml (RDD2020 / RDD2022).
    Images are linked (not copied) to save disk space and time. Absolute paths, so no yaml path errors.
    """
    import xml.etree.ElementTree as ET
    from detector import normalize_label
    names = db.DAMAGE_TYPES
    shutil.rmtree(out_dir, ignore_errors=True)
    for split in ("train", "val"):
        os.makedirs(os.path.join(out_dir, "images", split), exist_ok=True)
        os.makedirs(os.path.join(out_dir, "labels", split), exist_ok=True)

    cache, items = {}, []
    for dp, _, files in os.walk(dataset_dir):
        for f in files:
            if f.lower().endswith(IMG_EXT):
                p = os.path.join(dp, f)
                if india_only and "india" not in p.lower():
                    continue
                items.append(p)
    items.sort()
    if not items:
        sys.exit(f"no images found in {dataset_dir}")

    def is_val(p):
        parts = {x.lower() for x in os.path.relpath(p, dataset_dir).replace("\\", "/").split("/")}
        return bool(parts & {"val", "valid", "validation", "test"})

    has_val = any(is_val(p) for p in items)

    # Datasets without any yaml: work out the class ids that are used and pick a name list.
    fallback_names = class_names
    if not fallback_names:
        ids = {}
        for t in _label_files(dataset_dir):
            for row in open(t, encoding="utf-8", errors="ignore"):
                v = row.split()
                if len(v) >= 5:
                    k = int(float(v[0]))
                    ids[k] = ids.get(k, 0) + 1
        n_ids = (max(ids) + 1) if ids else 0
        fallback_names = next((v for k, v in sorted(DEFAULT_ID_NAMES.items()) if k >= n_ids), None)
        print(f"class ids used in label files (id: boxes): {dict(sorted(ids.items()))}", flush=True)
        if fallback_names:
            print("no class names in the dataset - assuming:",
                  {i: f"{n} -> {normalize_label(n)}" for i, n in enumerate(fallback_names[:n_ids])}, flush=True)
            print("(if this is wrong, pass --class-names with the right order)", flush=True)
    rng = random.Random(0)
    counts = {n: 0 for n in names}
    stats = {"train": 0, "val": 0, "labelled": 0, "no_label": 0, "unmapped_classes": set()}
    for i, img in enumerate(items):
        stem, _ = os.path.splitext(img)
        lines = None
        # YOLO label: .../images/.../x.jpg -> .../labels/.../x.txt (or next to the image)
        parts = img.replace("\\", "/").split("/")
        cands = [stem + ".txt"]
        for k in range(len(parts) - 1, -1, -1):
            if parts[k].lower() == "images":
                cands.insert(0, os.path.splitext("/".join(parts[:k] + ["labels"] + parts[k + 1:]))[0] + ".txt")
                break
        txt = next((c for c in cands if os.path.exists(c)), None)
        if txt:
            src_names = _names_for(img, dataset_dir, cache) or fallback_names
            lines = []
            for row in open(txt, encoding="utf-8", errors="ignore"):
                v = row.split()
                if len(v) < 5:
                    continue
                cls = int(float(v[0]))
                src = src_names[cls] if src_names and cls < len(src_names) else str(cls)
                dtype = normalize_label(src)
                if not dtype:
                    stats["unmapped_classes"].add(src)
                    continue
                if len(v) == 5:
                    box = v[1:5]
                else:  # polygon -> box
                    xs, ys = [float(a) for a in v[1::2]], [float(a) for a in v[2::2]]
                    box = [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs), max(ys) - min(ys)]
                lines.append(f"{names.index(dtype)} " + " ".join(f"{float(b):.6f}" for b in box))
                counts[dtype] += 1
        else:
            xml = None
            for c in (stem + ".xml",
                      stem.replace(os.sep + "images" + os.sep, os.sep + "annotations" + os.sep + "xmls" + os.sep) + ".xml",
                      stem.replace(os.sep + "images" + os.sep, os.sep + "annotations" + os.sep) + ".xml"):
                if os.path.exists(c):
                    xml = c
                    break
            if xml:
                root = ET.parse(xml).getroot()
                w = float(root.findtext("size/width") or 0)
                h = float(root.findtext("size/height") or 0)
                if not w or not h:
                    from PIL import Image
                    w, h = Image.open(img).size
                lines = []
                for obj in root.iter("object"):
                    src = obj.findtext("name") or ""
                    dtype = normalize_label(src)
                    bb = obj.find("bndbox")
                    if not dtype or bb is None:
                        stats["unmapped_classes"].add(src)
                        continue
                    x0, y0 = float(bb.findtext("xmin")), float(bb.findtext("ymin"))
                    x1, y1 = float(bb.findtext("xmax")), float(bb.findtext("ymax"))
                    lines.append(f"{names.index(dtype)} {(x0 + x1) / 2 / w:.6f} {(y0 + y1) / 2 / h:.6f} "
                                 f"{(x1 - x0) / w:.6f} {(y1 - y0) / h:.6f}")
                    counts[dtype] += 1
        if lines is None:
            stats["no_label"] += 1
            continue  # image without any annotation file: skip
        stats["labelled"] += 1
        split = ("val" if is_val(img) else "train") if has_val else ("val" if rng.random() < val_fraction else "train")
        stats[split] += 1
        name = f"{i:06d}{os.path.splitext(img)[1].lower()}"
        dst = os.path.join(out_dir, "images", split, name)
        try:
            os.symlink(os.path.abspath(img), dst)
        except OSError:
            shutil.copy(img, dst)
        with open(os.path.join(out_dir, "labels", split, f"{i:06d}.txt"), "w") as fh:
            fh.write("\n".join(lines))
    if stats["labelled"] == 0:
        sys.exit("found images but no YOLO .txt or VOC .xml labels next to them")
    if stats["val"] == 0:
        sys.exit("no validation images - check the dataset")
    yaml_path = os.path.join(out_dir, "data.yaml")
    with open(yaml_path, "w") as f:
        f.write(f"path: {os.path.abspath(out_dir)}\ntrain: images/train\nval: images/val\n")
        f.write("names:\n" + "".join(f"  {i}: {n}\n" for i, n in enumerate(names)))
    print(f"dataset ready: {stats['labelled']} labelled images (train {stats['train']}, val {stats['val']}), "
          f"{stats['no_label']} without labels skipped", flush=True)
    print("boxes per class:", {k: v for k, v in counts.items() if v}, flush=True)
    if stats["unmapped_classes"]:
        print("ignored classes (not road damage):", sorted(stats["unmapped_classes"])[:20], flush=True)
    return yaml_path


def voc_to_yolo(dataset_dir, out_dir, val_fraction=0.15, india_only=False):
    """Convert Pascal-VOC xml annotations into a YOLO dataset with the dashboard's classes."""
    import xml.etree.ElementTree as ET
    from detector import normalize_label
    names = db.DAMAGE_TYPES
    pairs = []
    for dp, _, files in os.walk(dataset_dir):
        for f in files:
            if not f.lower().endswith(".xml"):
                continue
            xml_path = os.path.join(dp, f)
            stem = os.path.splitext(f)[0]
            img = None
            for cand_dir in (dp, dp.replace("annotations" + os.sep + "xmls", "images"),
                             dp.replace("annotations", "images"), os.path.join(os.path.dirname(dp), "images")):
                for ext in (".jpg", ".jpeg", ".png"):
                    p = os.path.join(cand_dir, stem + ext)
                    if os.path.exists(p):
                        img = p
                        break
                if img:
                    break
            if img and (not india_only or "india" in img.lower()):
                pairs.append((img, xml_path))
    if not pairs:
        sys.exit(f"no data.yaml and no Pascal-VOC .xml annotations with images found in {dataset_dir}")
    random.Random(0).shuffle(pairs)
    n_val = max(1, int(len(pairs) * val_fraction))
    kept = 0
    for i, (img, xml_path) in enumerate(pairs):
        split = "val" if i < n_val else "train"
        root = ET.parse(xml_path).getroot()
        w = float(root.findtext("size/width") or 0)
        h = float(root.findtext("size/height") or 0)
        if not w or not h:
            from PIL import Image
            w, h = Image.open(img).size
        lines = []
        for obj in root.iter("object"):
            dtype = normalize_label(obj.findtext("name") or "")
            bb = obj.find("bndbox")
            if not dtype or bb is None:
                continue
            x0, y0 = float(bb.findtext("xmin")), float(bb.findtext("ymin"))
            x1, y1 = float(bb.findtext("xmax")), float(bb.findtext("ymax"))
            lines.append(f"{names.index(dtype)} {(x0 + x1) / 2 / w:.6f} {(y0 + y1) / 2 / h:.6f} "
                         f"{(x1 - x0) / w:.6f} {(y1 - y0) / h:.6f}")
        for sub in ("images", "labels"):
            os.makedirs(os.path.join(out_dir, sub, split), exist_ok=True)
        name = f"{i:05d}_{os.path.basename(img)}"
        shutil.copy(img, os.path.join(out_dir, "images", split, name))
        with open(os.path.join(out_dir, "labels", split, os.path.splitext(name)[0] + ".txt"), "w") as fh:
            fh.write("\n".join(lines))  # empty file = background image (no damage) - also useful
        kept += 1
    yaml_path = os.path.join(out_dir, "data.yaml")
    with open(yaml_path, "w") as f:
        f.write(f"path: {os.path.abspath(out_dir)}\ntrain: images/train\nval: images/val\n")
        f.write("names:\n" + "".join(f"  {i}: {n}\n" for i, n in enumerate(names)))
    print(f"converted {kept} images ({n_val} for validation) -> {yaml_path}")
    return yaml_path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", help="path to the dataset's data.yaml (YOLO format)")
    ap.add_argument("--dataset-dir", help="unzipped dataset folder (finds data.yaml or converts VOC xml)")
    ap.add_argument("--india-only", action="store_true", help="keep only images whose path contains 'India'")
    ap.add_argument("--class-names", help="comma-separated class names in id order, for datasets without a data.yaml, "
                                          "e.g. D00,D10,D20,D40,pothole")
    ap.add_argument("--model", default="yolov8n.pt", help="starting weights (yolov8n.pt = small & fast)")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--device", default=None, help="'0' for first GPU, 'cpu' for CPU")
    ap.add_argument("--fraction", type=float, default=1.0, help="use only this share of training images (e.g. 0.3 on CPU)")
    ap.add_argument("--patience", type=int, default=20, help="stop early if no improvement for N epochs")
    ap.add_argument("--workers", type=int, default=4, help="data-loading processes (lower it if you see 'bus error' / shared memory errors)")
    ap.add_argument("--resume", action="store_true", help="continue an interrupted training run (runs/road_damage/weights/last.pt)")
    ap.add_argument("--synthetic-demo", action="store_true", help="train briefly on generated images (pipeline check)")
    args = ap.parse_args()

    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit("ultralytics is not installed. Run:  pip install -r requirements-yolo.txt")

    if args.synthetic_demo:
        args.data = make_synthetic_dataset(os.path.join(ROOT, "datasets", "synthetic_yolo"))
        args.epochs = min(args.epochs, 5)
        args.imgsz = 416
        print("synthetic dataset written:", args.data)
    if not args.data and args.dataset_dir:
        args.data = build_unified_dataset(
            args.dataset_dir, os.path.join(ROOT, "datasets", "unified_yolo"), india_only=args.india_only,
            class_names=[c.strip() for c in args.class_names.split(",")] if args.class_names else None)
        print("using dataset:", args.data)
    if not args.data:
        sys.exit("give --dataset-dir path/to/dataset or --data path/to/data.yaml  (or use --synthetic-demo)")

    random.seed(0)
    last = os.path.join(ROOT, "runs", "road_damage", "weights", "last.pt")
    if args.resume and os.path.exists(last):
        print("resuming from", last, flush=True)
        try:
            YOLO(last).train(resume=True)
        except Exception as exc:  # finished runs cannot be resumed - that's fine
            print("resume not possible:", exc, flush=True)
        _finish(args)
        return
    model = YOLO(args.model)
    kw = dict(data=args.data, epochs=args.epochs, imgsz=args.imgsz, batch=args.batch,
              project=os.path.join(ROOT, "runs"), name="road_damage", exist_ok=True,
              fraction=args.fraction, patience=args.patience, workers=args.workers)
    if args.device:
        kw["device"] = args.device
    model.train(**kw)
    _finish(args)


def _finish(args):
    from ultralytics import YOLO
    best = os.path.join(ROOT, "runs", "road_damage", "weights", "best.pt")
    if not os.path.exists(best):
        sys.exit("training finished but best.pt was not found")
    os.makedirs(os.path.dirname(MODEL_OUT), exist_ok=True)
    shutil.copy(best, MODEL_OUT)
    metrics = YOLO(MODEL_OUT).val(data=args.data, imgsz=args.imgsz, verbose=False)
    print(f"\nSaved {MODEL_OUT}")
    print(f"Validation mAP50: {metrics.box.map50:.3f}   mAP50-95: {metrics.box.map:.3f}")
    print(f"Precision: {metrics.box.mp:.3f}   Recall: {metrics.box.mr:.3f}")
    print("Per-class mAP50:")
    for i, ap50 in zip(metrics.box.ap_class_index, metrics.box.ap50):
        print(f"  {metrics.names[int(i)]:20s} {ap50:.3f}")
    print("Restart `python app.py` - the dashboard header will show the YOLO detector.")
    print("For the free Render plan, also run export_onnx.bat and push models/road_damage.onnx (README 1c).")


if __name__ == "__main__":
    main()
