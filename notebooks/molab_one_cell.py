# ===== Road-damage YOLO training: paste ALL of this into ONE Python cell in molab and run it =====
# Needs in the molab Files panel: the NEWEST road-damage-dashboard zip and kaggle.json. Turn the GPU on first.
# Safe to run again: it re-uses the downloaded dataset and CONTINUES an interrupted training run.
# Everything is inside one function, so it never clashes with names in your other marimo cells.

def _train_road_damage(CLASS_NAMES=None):
    # CLASS_NAMES: only if the dataset has no data.yaml AND the printed guess is wrong,
    # e.g. _train_road_damage("D00,D10,D20,D40,pothole")
    import glob, json, os, shutil, subprocess, sys, zipfile
    import marimo as mo

    def need(pkg, module=None):
        try:
            __import__(module or pkg)
        except ImportError:
            print(f"installing {pkg} ...", flush=True)
            for cmd in (["uv", "pip", "install", "-q", "--python", sys.executable, pkg],
                        [sys.executable, "-m", "pip", "install", "-q", pkg]):
                try:
                    if subprocess.run(cmd).returncode == 0:
                        break
                except FileNotFoundError:
                    pass

    def find(pattern):
        for base in (os.getcwd(), os.path.expanduser("~")):
            hits = [h for h in glob.glob(os.path.join(base, "**", pattern), recursive=True) if "/work/" not in h]
            if hits:
                return max(hits, key=os.path.getmtime)  # newest upload, e.g. "road-damage-dashboard (2).zip"
        raise FileNotFoundError(f"could not find {pattern} - upload it in the Files panel")

    need("ultralytics")
    need("kagglehub")

    # 1. unpack the project (keeps earlier training results so it can resume)
    zip_path = find("road-damage-dashboard*.zip")
    work = os.path.abspath("work")
    zipfile.ZipFile(zip_path).extractall(work)
    project = os.path.join(work, "road-damage-dashboard")
    print("project:", zip_path, "->", project, flush=True)

    # 2. Kaggle login + dataset download (cached after the first time)
    creds = json.load(open(find("kaggle.json")))
    os.environ["KAGGLE_USERNAME"], os.environ["KAGGLE_KEY"] = creds["username"], creds["key"]
    data = os.environ.get("RDD_LOCAL_DATA")  # (only for testing)
    if not data:
        import kagglehub
        data = kagglehub.dataset_download("badri467/mwpd-rdd-india-japan-dataset")
    n_imgs = sum(f.lower().endswith((".jpg", ".jpeg", ".png")) for _, _, fs in os.walk(data) for f in fs)
    print(f"dataset: {data} ({n_imgs} images)", flush=True)

    # 3. train (GPU: full data; CPU: smaller/faster setup). Full log -> train_log.txt
    import torch
    if torch.cuda.is_available():
        print("GPU:", torch.cuda.get_device_name(0), "- expect about 45-75 minutes", flush=True)
        args = ["--model", "yolov8s.pt", "--epochs", "40", "--imgsz", "640", "--batch", "16", "--device", "0"]
    else:
        print("No GPU - using a small, faster setup (about 1-2 hours)", flush=True)
        frac = str(min(1.0, round(2000 / max(n_imgs, 1), 2)))
        args = ["--model", "yolov8n.pt", "--epochs", "20", "--imgsz", "416", "--batch", "16", "--device", "cpu", "--fraction", frac]
    args += ["--workers", "2", "--patience", "10", "--resume"]
    if CLASS_NAMES:
        args += ["--class-names", CLASS_NAMES]
    log_path = os.path.abspath("train_log.txt")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    with open(log_path, "w") as log:
        proc = subprocess.Popen([sys.executable, "-u", "scripts/train_yolo.py", "--dataset-dir", data, *args],
                                cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        for line in proc.stdout:
            log.write(line)
            log.flush()
            for part in line.rstrip().split("\r"):
                part = part.strip()
                # hide the half-finished progress-bar updates, show everything else
                if part and not (("━" in part or "──" in part) and "100%" not in part):
                    print(part[-200:], flush=True)
        proc.wait()

    # 4. results next to this notebook (they show in the Files panel)
    model = os.path.join(project, "models", "road_damage.pt")
    if proc.returncode == 0 and os.path.exists(model):
        shutil.copy(model, "road_damage.pt")
        for chart in ("results.png", "confusion_matrix.png", "BoxPR_curve.png", "PR_curve.png"):
            p = os.path.join(project, "runs", "road_damage", chart)
            if os.path.exists(p):
                shutil.copy(p, chart)
        print("DONE: road_damage.pt is in the Files panel (refresh it) - or use the button below.", flush=True)
        result = mo.download(data=open("road_damage.pt", "rb").read(), filename="road_damage.pt",
                             label="Download road_damage.pt")
    else:
        tail = "".join(open(log_path).readlines()[-40:])
        result = mo.md(f"**Training failed (exit code {proc.returncode}).** Last lines of `train_log.txt` "
                       f"(take a screenshot of this error):\n```\n{tail}\n```")
    return result


_train_road_damage()
