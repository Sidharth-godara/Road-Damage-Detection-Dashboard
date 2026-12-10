"""
storage.py - where uploaded road photos are kept.

* Default (your own computer): the folder static/uploads/.
* Online: any S3-compatible bucket - Supabase Storage, Cloudflare R2, AWS S3 ... - so photos
  survive restarts. Set these settings (environment variables / Space secrets):

    RDD_S3_BUCKET       bucket name, e.g. road-photos   (keep the bucket PRIVATE)
    RDD_S3_ENDPOINT     e.g. https://<project>.supabase.co/storage/v1/s3   (leave empty for AWS)
    RDD_S3_REGION       e.g. ap-south-1
    RDD_S3_ACCESS_KEY   access key id
    RDD_S3_SECRET_KEY   secret access key

The database always stores the same short path ("uploads/<name>.jpg"). The app serves photos at
/media/<path> to logged-in users only, reading from the bucket or from the local folder.
"""
import mimetypes
import os
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
BUCKET = os.environ.get("RDD_S3_BUCKET", "").strip()

_client = None
_lock = threading.Lock()


def enabled():
    return bool(BUCKET)


def label():
    return f"bucket '{BUCKET}'" if enabled() else "local folder static/uploads"


def _s3():
    global _client
    with _lock:
        if _client is None:
            import boto3
            from botocore.config import Config
            _client = boto3.client(
                "s3",
                endpoint_url=os.environ.get("RDD_S3_ENDPOINT") or None,
                region_name=os.environ.get("RDD_S3_REGION") or None,
                aws_access_key_id=os.environ.get("RDD_S3_ACCESS_KEY") or None,
                aws_secret_access_key=os.environ.get("RDD_S3_SECRET_KEY") or None,
                config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
            )
        return _client


def save(rel_path):
    """Called after a file was written to static/<rel_path>. Online it goes to the bucket and the
    local copy is removed (the container's disk is wiped on restart anyway)."""
    if not enabled():
        return
    local = os.path.join(STATIC_DIR, rel_path)
    ctype = mimetypes.guess_type(local)[0] or "application/octet-stream"
    _s3().upload_file(local, BUCKET, rel_path, ExtraArgs={"ContentType": ctype})
    os.remove(local)


def load(rel_path):
    """(bytes, content type) of a stored photo, or None if it is not in the bucket."""
    if not enabled():
        return None
    try:
        obj = _s3().get_object(Bucket=BUCKET, Key=rel_path)
    except Exception:
        return None
    return obj["Body"].read(), obj.get("ContentType") or mimetypes.guess_type(rel_path)[0]
