"""
deploy_to_huggingface.py - put the dashboard online for free on Hugging Face Spaces.

You get a public https:// address (works on any phone, no certificate warning).

Before running:
  1. Make a free account at https://huggingface.co/join
  2. Make a token: https://huggingface.co/settings/tokens -> "Create new token" -> type "Write" -> copy it
  3. Put your trained model at models/road_damage.pt (optional, otherwise the demo detector is used)

Run:  python deploy_to_huggingface.py        (or double-click deploy_to_huggingface.bat)
Run it again any time to upload your latest changes.
"""
import getpass
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SPACE_HEADER = """---
title: Road Damage Dashboard
emoji: 🛣️
colorFrom: blue
colorTo: red
sdk: docker
app_port: 7860
pinned: false
---

"""
IGNORE = ["venv/**", ".venv/**", "**/__pycache__/**", "*.pyc", ".pytest_cache/**", "road_damage.db",
          ".secret_key", "static/uploads/*.jpg", "static/uploads/*.jpeg", "static/uploads/*.png",
          "static/uploads/*.webp", "static/uploads/*.heic", "datasets/**", "runs/**",
          "static/images/dataset/**", "*.zip", ".git/**", "README.md"]


def main():
    try:
        from huggingface_hub import HfApi
    except ImportError:
        sys.exit("Run this first:  pip install huggingface_hub")

    token = os.environ.get("HF_TOKEN") or getpass.getpass("Paste your Hugging Face WRITE token (hidden) and press Enter: ").strip()
    api = HfApi(token=token)
    try:
        user = api.whoami()["name"]
    except Exception as e:
        sys.exit(f"Token not accepted ({e}). Make a token with type 'Write' and try again.")

    name = input("Name for your online dashboard [road-damage-dashboard]: ").strip() or "road-damage-dashboard"
    name = re.sub(r"[^A-Za-z0-9._-]", "-", name)
    repo_id = f"{user}/{name}"

    if os.path.exists(os.path.join(ROOT, "models", "road_damage.pt")):
        print("Found models/road_damage.pt - your YOLO model will be uploaded too.")
    else:
        print("NOTE: models/road_damage.pt not found - the online app will use the demo detector.")

    print(f"Creating Space {repo_id} ...")
    api.create_repo(repo_id, repo_type="space", space_sdk="docker", exist_ok=True)

    print("Uploading files (the model can take a minute) ...")
    api.upload_folder(folder_path=ROOT, repo_id=repo_id, repo_type="space", ignore_patterns=IGNORE,
                      commit_message="Deploy road damage dashboard")
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
        readme = SPACE_HEADER + f.read()
    api.upload_file(path_or_fileobj=readme.encode("utf-8"), path_in_repo="README.md", repo_id=repo_id,
                    repo_type="space", commit_message="Space settings")

    sub = f"{user}-{name}".lower().replace("_", "-").replace(".", "-")
    print("\nDone! Hugging Face is now building the app (first time about 5-10 minutes).")
    print(f"  Build progress:     https://huggingface.co/spaces/{repo_id}")
    print(f"  Your dashboard:     https://{sub}.hf.space")
    print(f"  Phone sensor mode:  https://{sub}.hf.space/phone")
    print("Open the .hf.space address directly on the phone (not the huggingface.co page).")


if __name__ == "__main__":
    main()
