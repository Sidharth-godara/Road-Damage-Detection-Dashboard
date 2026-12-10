"""
deploy_to_huggingface.py - put the dashboard online for free on Hugging Face Spaces.

You get a public https:// address (works on any phone, no certificate warning).

Before running:
  1. Make a free account at https://huggingface.co/join
  2. Make a token: https://huggingface.co/settings/tokens -> "Create new token" -> type "Write" -> copy it
  3. Put your trained model at models/road_damage.pt (optional, otherwise the demo detector is used)

Run:  python deploy_to_huggingface.py        (or double-click deploy_to_huggingface.bat)
Run it again any time to upload your latest changes.

The first time, answer "y" when it asks about the official login. Online the demo accounts
(admin / admin123) are switched off, so this is how the real official account is made. It saves
these as private Space secrets: RDD_ADMIN_USERNAME, RDD_ADMIN_PASSWORD, RDD_SECRET_KEY, RDD_SENSOR_KEY.
"""
import getpass
import os
import re
import secrets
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

    ask = input("Set up (or change) the official login and security keys? Needed the first time [y/N]: ")
    if ask.strip().lower().startswith("y"):
        set_secrets(api, repo_id)

    ask = input("Connect a permanent database and photo storage (Supabase, see README 1d)? [y/N]: ")
    if ask.strip().lower().startswith("y"):
        set_storage_secrets(api, repo_id)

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


def set_secrets(api, repo_id):
    username = input("Official username [officer]: ").strip().lower() or "officer"
    while True:
        pw = getpass.getpass("Official password, at least 10 characters (hidden): ")
        if len(pw) < 10:
            print("Too short, try again.")
        elif getpass.getpass("Repeat password: ") != pw:
            print("Passwords do not match, try again.")
        else:
            break
    sensor_key = secrets.token_urlsafe(24)
    values = {"RDD_ADMIN_USERNAME": username, "RDD_ADMIN_PASSWORD": pw,
              "RDD_SECRET_KEY": secrets.token_hex(32), "RDD_SENSOR_KEY": sensor_key}
    for key, value in values.items():
        api.add_space_secret(repo_id, key, value)
    print(f"Saved. Official login: {username} (at /admin/login).")
    print(f"Bus sensor key (give it only to the bus devices / bus_simulator --api-key):  {sensor_key}")
    print("Everyone is logged out once, because the login key changed.")


def set_storage_secrets(api, repo_id):
    print("Paste each value from Supabase (press Enter to skip one and keep its old value).")
    fields = [("DATABASE_URL", "Database connection string (Session pooler, starts with postgresql://)", True),
              ("RDD_S3_BUCKET", "Storage bucket name [road-photos]", False),
              ("RDD_S3_ENDPOINT", "Storage S3 endpoint (https://....supabase.co/storage/v1/s3)", False),
              ("RDD_S3_REGION", "Storage region (for example ap-south-1)", False),
              ("RDD_S3_ACCESS_KEY", "S3 access key ID", True),
              ("RDD_S3_SECRET_KEY", "S3 secret access key", True)]
    for key, prompt, hidden in fields:
        value = (getpass.getpass(prompt + " (hidden): ") if hidden else input(prompt + ": ")).strip()
        if key == "RDD_S3_BUCKET" and not value:
            value = "road-photos"
        if value:
            api.add_space_secret(repo_id, key, value)
    print("Saved. Records and photos now survive restarts.")


if __name__ == "__main__":
    main()
