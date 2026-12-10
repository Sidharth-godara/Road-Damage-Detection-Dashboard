import marimo

__generated_with = "0.10.0"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    mo.md(
        """
        # Train the road-damage AI model on marimo molab

        This notebook trains a **YOLOv8** detector on the report's Kaggle dataset (*MWPD + RDD_INDIA_JAPAN*) and
        gives you `road_damage.pt` for the dashboard's `models/` folder.

        **Before you start:** turn on the **GPU** with the notebook specs button in the top bar (molab gives a free
        NVIDIA GPU). It works without a GPU too, but training is much slower (see step 3).

        Run the cells from top to bottom. Each step waits for you to click its button.
        """
    )
    return (mo,)


@app.cell
def _(mo):
    import torch
    has_gpu = torch.cuda.is_available()
    mo.md(
        f"**GPU found:** {torch.cuda.get_device_name(0)} - training will take about 30-60 minutes."
        if has_gpu else
        "**No GPU found.** Turn it on with the notebook specs button and restart, or continue on CPU "
        "(a smaller, faster setup is used automatically: about 1-2 hours)."
    )
    return has_gpu, torch


@app.cell
def _(mo):
    project_zip = mo.ui.file(filetypes=[".zip"], label="1. Upload road-damage-dashboard.zip")
    kaggle_json = mo.ui.file(filetypes=[".json"], label="2. Upload kaggle.json (Kaggle -> Settings -> API -> Create New Token)")
    mo.vstack([project_zip, kaggle_json])
    return kaggle_json, project_zip


@app.cell
def _(kaggle_json, mo, project_zip):
    import io, json, os, zipfile
    mo.stop(not project_zip.value or not kaggle_json.value, mo.md("Upload both files above to continue."))

    WORK = os.path.abspath("work")
    os.makedirs(WORK, exist_ok=True)
    zipfile.ZipFile(io.BytesIO(project_zip.contents())).extractall(WORK)
    PROJECT = os.path.join(WORK, "road-damage-dashboard")

    creds = json.loads(kaggle_json.contents())
    os.environ["KAGGLE_USERNAME"] = creds["username"]
    os.environ["KAGGLE_KEY"] = creds["key"]
    mo.md(f"Project unpacked to `{PROJECT}`. Kaggle user: **{creds['username']}**")
    return PROJECT, WORK, os


@app.cell
def _(mo):
    download_btn = mo.ui.run_button(label="3a. Download the Kaggle dataset")
    download_btn
    return (download_btn,)


@app.cell
def _(PROJECT, download_btn, mo, os):
    mo.stop(not download_btn.value, mo.md("Click the button above to download the dataset (a few minutes)."))
    import kagglehub  # marimo installs it automatically if missing
    DATA = kagglehub.dataset_download("badri467/mwpd-rdd-india-japan-dataset")
    n_imgs = sum(f.lower().endswith((".jpg", ".jpeg", ".png")) for _, _, fs in os.walk(DATA) for f in fs)
    mo.md(f"Dataset downloaded to `{DATA}` - **{n_imgs} images** found.")
    return DATA, n_imgs


@app.cell
def _(has_gpu, mo, n_imgs):
    # GPU: full dataset, small-medium model. CPU: nano model, subset, smaller images, fewer epochs.
    if has_gpu:
        settings = dict(model="yolov8s.pt", epochs=60, imgsz=640, batch=16, device="0", fraction=1.0)
    else:
        frac = min(1.0, round(2000 / max(n_imgs, 1), 2))  # about 2000 training images
        settings = dict(model="yolov8n.pt", epochs=20, imgsz=416, batch=16, device="cpu", fraction=frac)
    train_btn = mo.ui.run_button(label="3b. Start training")
    mo.vstack([mo.md(f"Training settings: `{settings}`"), train_btn])
    return settings, train_btn


@app.cell
def _(DATA, PROJECT, mo, settings, train_btn):
    import subprocess, sys
    mo.stop(not train_btn.value, mo.md("Click **Start training**. Progress is printed below. Keep this tab open."))
    cmd = [sys.executable, "scripts/train_yolo.py", "--dataset-dir", DATA,
           "--model", settings["model"], "--epochs", str(settings["epochs"]), "--imgsz", str(settings["imgsz"]),
           "--batch", str(settings["batch"]), "--device", settings["device"], "--fraction", str(settings["fraction"])]
    print("running:", " ".join(cmd), flush=True)
    log_lines = []
    proc = subprocess.Popen(cmd, cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in proc.stdout:
        line = line.rstrip()
        if line.strip():
            log_lines.append(line)
            if "Epoch" in line or "mAP" in line or "all " in line or "Saved" in line or "Precision" in line or line.startswith("  "):
                print(line[-200:], flush=True)
    proc.wait()
    summary = "\n".join(l for l in log_lines if l.startswith(("Validation", "Precision", "Per-class", "  ", "Saved")))
    mo.md(f"### Training finished (exit code {proc.returncode})\n```\n{summary[-3000:]}\n```")
    return


@app.cell
def _(PROJECT, mo, os, train_btn):
    mo.stop(not train_btn.value)
    model_path = os.path.join(PROJECT, "models", "road_damage.pt")
    mo.stop(not os.path.exists(model_path), mo.md("No model yet - check the training log above."))
    results_png = os.path.join(PROJECT, "runs", "road_damage", "results.png")
    cm_png = os.path.join(PROJECT, "runs", "road_damage", "confusion_matrix.png")
    items = [mo.md("## 4. Download the model and charts for your report"),
             mo.download(data=open(model_path, "rb").read(), filename="road_damage.pt", label="Download road_damage.pt")]
    for p in (results_png, cm_png):
        if os.path.exists(p):
            items += [mo.download(data=open(p, "rb").read(), filename=os.path.basename(p), label=f"Download {os.path.basename(p)}"),
                      mo.image(src=open(p, "rb").read(), width=700)]
    mo.vstack(items)
    return (model_path,)


@app.cell
def _(mo):
    test_photo = mo.ui.file(filetypes=[".jpg", ".jpeg", ".png"], label="5. (Optional) test the model on your own road photo")
    test_photo
    return (test_photo,)


@app.cell
def _(mo, model_path, test_photo):
    mo.stop(not test_photo.value)
    from ultralytics import YOLO
    from PIL import Image
    import io as _io
    img = Image.open(_io.BytesIO(test_photo.contents())).convert("RGB")
    res = YOLO(model_path).predict(img, conf=0.25, verbose=False)[0]
    found = [f"{res.names[int(c)]} ({float(s):.2f})" for c, s in zip(res.boxes.cls, res.boxes.conf)]
    mo.vstack([mo.md("**Found:** " + (", ".join(found) or "no damage")),
               mo.image(src=Image.fromarray(res.plot()[:, :, ::-1]), width=700)])
    return


@app.cell
def _(mo):
    mo.md(
        """
        ## 6. Use it in the dashboard (on your laptop)
        1. Copy `road_damage.pt` into the dashboard's `models/` folder.
        2. Run `pip install -r requirements-yolo.txt` (PyTorch + Ultralytics).
        3. Start the app again. The header badge will say **detector: YOLO model**.
        """
    )
    return


if __name__ == "__main__":
    app.run()
