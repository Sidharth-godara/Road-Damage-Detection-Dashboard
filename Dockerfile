# Docker image for Render (free), Hugging Face Spaces, or anywhere Docker runs:
#   docker build -t rdd . && docker run -p 7860:7860 rdd
#
# By default the image is LIGHT (fits the 512 MB RAM of free hosts). It runs your YOLO model from
# models/road_damage.onnx (make it with export_onnx.bat), or the rule-based detector if that file is missing.
# To use the .pt model with full PyTorch instead (needs about 1.5 GB RAM, a paid instance), build with
#   docker build --build-arg WITH_YOLO=1 -t rdd .
# and put your weights at models/road_damage.pt.
FROM python:3.11-slim-bookworm

ARG WITH_YOLO=0

# libGL / glib are needed by OpenCV (only used by the YOLO library)
RUN if [ "$WITH_YOLO" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
      && rm -rf /var/lib/apt/lists/*; \
    fi

# Some hosts run the container as user 1000, so the app folder must be writable by it
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt requirements-yolo.txt requirements-cloud.txt ./
# CPU-only PyTorch is ~10x smaller than the default GPU build
RUN if [ "$WITH_YOLO" = "1" ]; then \
      pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
      && pip install --no-cache-dir -r requirements-yolo.txt; \
    fi \
    && pip install --no-cache-dir -r requirements.txt -r requirements-cloud.txt gunicorn

COPY --chown=user . .
RUN mkdir -p static/uploads && chown -R user:user /app
USER user

# RDD_ONLINE=1: login cookies for https, no demo accounts, no fake sample data
# MALLOC_ARENA_MAX=2: stops memory from growing with many threads (important on 512 MB plans)
ENV PORT=7860 PYTHONUNBUFFERED=1 YOLO_CONFIG_DIR=/tmp/Ultralytics RDD_ONLINE=1 MALLOC_ARENA_MAX=2
EXPOSE 7860
# 1 worker (keeps memory low), several threads for many visitors
CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT} --workers 1 --threads 8 --timeout 180"]
