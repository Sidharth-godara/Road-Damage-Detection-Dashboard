# Docker image for Hugging Face Spaces (free, gives a public https:// address).
# Also works anywhere Docker runs:  docker build -t rdd . && docker run -p 7860:7860 rdd
FROM python:3.11-slim-bookworm

# libGL / glib are needed by OpenCV (used by the YOLO library)
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face runs the container as user 1000, so the app folder must be writable by it
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt requirements-yolo.txt requirements-cloud.txt ./
# CPU-only PyTorch is ~10x smaller than the default GPU build
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements-yolo.txt -r requirements-cloud.txt gunicorn

COPY --chown=user . .
RUN mkdir -p static/uploads && chown -R user:user /app
USER user

ENV PORT=7860 PYTHONUNBUFFERED=1 YOLO_CONFIG_DIR=/tmp/Ultralytics
EXPOSE 7860
# 1 worker (SQLite + one YOLO model in memory), several threads for many visitors
CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT} --workers 1 --threads 8 --timeout 180"]
