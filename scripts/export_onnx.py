"""
export_onnx.py - turn your trained YOLO model (models/road_damage.pt) into models/road_damage.onnx.

Why: the ONNX file runs with the small `onnxruntime` package instead of PyTorch, so the real
YOLO detector fits in the 512 MB memory of free hosts such as Render. Same weights, same results.

Run on the laptop that has road_damage.pt (needs: pip install -r requirements-yolo.txt onnx onnxslim):
    python scripts/export_onnx.py
or double-click export_onnx.bat. Then commit and push models/road_damage.onnx.
"""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PT = os.path.join(ROOT, "models", "road_damage.pt")
ONNX = os.path.join(ROOT, "models", "road_damage.onnx")


def main():
    pt = sys.argv[1] if len(sys.argv) > 1 else PT
    if not os.path.exists(pt):
        sys.exit(f"Model not found: {pt}\nPut your trained road_damage.pt in the models folder first.")
    try:
        from ultralytics import YOLO
    except ImportError:
        sys.exit("Run this first:  pip install -r requirements-yolo.txt onnx onnxslim")
    model = YOLO(pt)
    imgsz = model.model.args.get("imgsz", 640) if hasattr(model.model, "args") else 640
    print(f"Exporting {os.path.basename(pt)} (image size {imgsz}) to ONNX ...")
    # dynamic=True keeps the same picture shapes as the .pt model uses, so results match
    out = model.export(format="onnx", imgsz=imgsz, dynamic=True, simplify=True, opset=12)
    if os.path.abspath(out) != os.path.abspath(ONNX):
        shutil.move(out, ONNX)
    mb = os.path.getsize(ONNX) / 1e6
    print(f"\nDone: models/road_damage.onnx ({mb:.1f} MB)")
    print("Next: commit and push it (GitHub Desktop, or: git add models/road_damage.onnx && git commit -m "
          "\"Add ONNX model\" && git push). Render redeploys by itself and uses the YOLO model.")


if __name__ == "__main__":
    main()
