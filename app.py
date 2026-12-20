"""
app.py - Flask backend for the Road Damage Detection & Mapping Dashboard.

Run:  python app.py      then open http://127.0.0.1:5000

REST API (all JSON unless noted)
  GET    /api/detections            list records (filters: type, severity, status, source, area, from, to, q)
  GET    /api/detections/<id>       one record
  POST   /api/detections            add a record (used by live sensors / bus simulator)
  PATCH  /api/detections/<id>       change status (Reported / In Progress), severity, notes
  GET    /api/repairs               repair history (hazards the AI verified as repaired)
  POST   /api/photo-gps             read GPS location from a photo (EXIF) before uploading
  GET    /api/stats                 counts for the stat cards and charts (same filters)
  GET    /api/priority?limit=10     maintenance priority ranking
  POST   /api/detect                upload a road photo -> run detector -> store detections,
                                    or verify nearby hazards as repaired if the photo is clean
  GET    /api/export.csv            download filtered records as CSV
  GET    /api/export.geojson        download filtered records as GeoJSON (for QGIS / Google Earth)
  GET    /api/meta                  categories, severities, areas, detector engine
"""
import csv
import io
import json
import os
import uuid
from collections import Counter
from datetime import datetime, timedelta

from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory, url_for

import auth
import database as db
import detector
import privacy_blur
import storage
from priority import add_priority
from sample_data import ensure_sample_data, sample_data_enabled

try:
    from flask_cors import CORS
except ImportError:  # Flask-CORS only matters when the frontend is served separately
    CORS = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".heic", ".heif"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB uploads
app.json.sort_keys = False  # keep chart order (Low/Medium/High, top areas first)
if CORS:
    CORS(app)
app.secret_key = auth.secret_key()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.register_blueprint(auth.bp)
if os.environ.get("SPACE_ID") or os.environ.get("RDD_ONLINE"):
    # Online (Hugging Face Spaces shows the app inside an iframe on huggingface.co):
    # the login cookie must be allowed there, which browsers only do for Secure + SameSite=None.
    app.config.update(SESSION_COOKIE_SAMESITE="None", SESSION_COOKIE_SECURE=True)
    from werkzeug.middleware.proxy_fix import ProxyFix
    # x_for=1: use the visitor's real IP (from the host's proxy) for rate limiting
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

OPEN_API = {"/api/me"}            # needs no login
UPLOAD_API = {"/api/detect", "/api/detections"}  # POSTs here count toward the upload limit


@app.before_request
def protect_api():
    """Every /api route needs a login. Bus sensors may POST /api/detections with the X-API-Key header.
    On your own computer with no RDD_SENSOR_KEY set, that POST stays open so the bus simulator works."""
    path = request.path
    if path.startswith(("/static/uploads/", "/media/")) and auth.current_user() is None:
        return _bad("log in first", 401)  # citizens' photos are only for logged-in users
    if not path.startswith("/api/") or path in OPEN_API:
        return None
    logged_in = auth.current_user() is not None
    if not logged_in:
        sensor_post = request.method == "POST" and path == "/api/detections"
        local_open = sensor_post and not auth.is_online() and not os.environ.get("RDD_SENSOR_KEY")
        if not (sensor_post and auth.sensor_key_ok()) and not local_open:
            return _bad("log in first (or send a valid X-API-Key for sensor data)", 401)
    if request.method == "POST" and path in UPLOAD_API and not auth.sensor_key_ok():  # trusted buses skip the limit
        who = "user:" + auth.current_user()["username"] if logged_in else None
        if auth.is_limited("upload", who):
            return _bad("too many uploads, wait a few minutes and try again", 429)
        auth.hit("upload", who)
    return None


@app.context_processor
def template_flags():
    return {"demo_users": auth.demo_users_enabled(), "sample_data": sample_data_enabled(),
            "is_super_admin": auth.is_super_admin(), "google_login": auth.google_enabled(),
            "site_url": site_url(), "google_verification": os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()}


MEDIA_PREFIXES = ("uploads/", "images/")


@app.route("/media/<path:rel>")
def media(rel):
    """A road photo: from the cloud bucket when one is set, otherwise from static/. Login needed."""
    if not rel.startswith(MEDIA_PREFIXES) or ".." in rel:
        abort(404)
    if rel.startswith("uploads/"):
        found = storage.load(rel)
        if found:
            data, ctype = found
            return Response(data, mimetype=ctype, headers={"Cache-Control": "private, max-age=86400"})
    return send_from_directory(os.path.join(BASE_DIR, "static"), rel, max_age=86400)


def _filters():
    keys = ("type", "severity", "status", "source", "area", "from", "to", "q", "include_repaired")
    return {k: request.args.get(k, "").strip() for k in keys if request.args.get(k, "").strip()}


def _events_with_priority(filters=None):
    """Priority uses ALL open hazards for the cluster score, then filters."""
    all_events = add_priority(db.query_events({"include_repaired": "1"}))
    wanted = {e["id"] for e in db.query_events(filters)}
    return [e for e in all_events if e["id"] in wanted]


def _bad(msg, code=400):
    return jsonify({"error": msg}), code


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------
@app.route("/")
def index():
    """Logged in: the dashboard. Visitors (and Google): the citizen login page, shown here directly
    (not a redirect) so search engines and the Search Console verification tag see it at the site's address."""
    if auth.current_user() is None:
        return render_template("login.html", role="citizen", error=None, next="")
    return render_template("index.html", user=auth.current_user())


# ---------------- search engines ----------------
def site_url():
    """Public address of the site, e.g. https://road-damage-dashboard.onrender.com (no trailing slash)."""
    base = (os.environ.get("RDD_SITE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    if base:
        return base
    root = request.url_root.rstrip("/")
    if auth.is_online() and root.startswith("http://"):
        root = "https://" + root[len("http://"):]
    return root


PUBLIC_PAGES = ["/", "/register", "/privacy"]


@app.route("/robots.txt")
def robots():
    body = "\n".join(["User-agent: *", "Allow: /", "Disallow: /api/", "Disallow: /admin/", "Disallow: /media/",
                      "Disallow: /static/uploads/", "Disallow: /account", "Disallow: /phone", "Disallow: /reset/",
                      "Disallow: /auth/", "", f"Sitemap: {site_url()}/sitemap.xml", ""])
    return Response(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    urls = "".join(f"<url><loc>{site_url()}{p}</loc><changefreq>weekly</changefreq>"
                   f"<priority>{'1.0' if p == '/' else '0.5'}</priority></url>" for p in PUBLIC_PAGES)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>')
    return Response(xml, mimetype="application/xml")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "favicon.ico", max_age=604800)


# ---------------- install on the home screen (web app manifest + service worker) ----------------
@app.route("/manifest.webmanifest")
def manifest():
    data = {
        "name": "Road Damage Dashboard - Bengaluru",
        "short_name": "Road Damage",
        "description": "Report potholes and road cracks with one photo; AI maps them for repair.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#14325c",
        "theme_color": "#14325c",
        "icons": [
            {"src": url_for("static", filename="brand/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename="brand/icon-512.png"), "sizes": "512x512", "type": "image/png"},
        ],
    }
    return Response(json.dumps(data), mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    """Tiny service worker so phones offer "Install app". It caches nothing: every page and
    photo still comes from the server, so logins and live data are never stale."""
    js = ("self.addEventListener('install', () => self.skipWaiting());\n"
          "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n"
          "self.addEventListener('fetch', () => {});\n")
    resp = Response(js, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/phone")
@auth.login_required
def phone():
    """Phone Sensor Mode: the phone's accelerometer + GPS send live jolts (open with https)."""
    return render_template("phone.html", user=auth.current_user())


# --------------------------------------------------------------------------
# Records
# --------------------------------------------------------------------------
@app.route("/api/detections", methods=["GET"])
def list_detections():
    events = _events_with_priority(_filters())
    return jsonify({"count": len(events), "detections": events})


@app.route("/api/detections/<int:event_id>", methods=["GET"])
def get_detection(event_id):
    ev = next((e for e in _events_with_priority({"include_repaired": "1"}) if e["id"] == event_id), None)
    return jsonify(ev) if ev else _bad("not found", 404)


def _validate_record(data):
    try:
        lat, lon = float(data["latitude"]), float(data["longitude"])
    except (KeyError, TypeError, ValueError):
        return None, "latitude and longitude are required numbers"
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, "coordinates out of range"
    dtype = data.get("damage_type")
    if dtype not in db.DAMAGE_TYPES:
        dtype = detector.normalize_label(dtype or "")
        if not dtype:
            return None, f"damage_type must be one of {db.DAMAGE_TYPES}"
    sev = data.get("severity", "Medium")
    if sev not in db.SEVERITIES:
        return None, f"severity must be one of {db.SEVERITIES}"
    try:
        conf = float(data.get("confidence", 0.5))
    except (TypeError, ValueError):
        return None, "confidence must be a number"
    if not 0 <= conf <= 1:
        return None, "confidence must be between 0 and 1"
    source = data.get("data_source", "live_sensor")
    if source not in db.DATA_SOURCES:
        return None, f"data_source must be one of {db.DATA_SOURCES}"
    rec = {"latitude": lat, "longitude": lon, "damage_type": dtype, "severity": sev,
           "confidence": round(conf, 3), "data_source": source,
           "timestamp": data.get("timestamp") or db.now_str(),
           "image_name": data.get("image_name"), "image_path": data.get("image_path"),
           "bus_id": data.get("bus_id"), "notes": data.get("notes"), "area": data.get("area")}
    return rec, None


@app.route("/api/detections", methods=["POST"])
def add_detection():
    rec, err = _validate_record(request.get_json(silent=True) or {})
    if err:
        return _bad(err)
    ev, merged = db.insert_event(rec)
    return jsonify({"detection": ev, "merged_with_existing": merged}), (200 if merged else 201)


@app.route("/api/detections/<int:event_id>", methods=["PATCH"])
@auth.official_required
def patch_detection(event_id):
    data = request.get_json(silent=True) or {}
    if data.get("status") == "Repaired":
        return _bad("a hazard is marked Repaired only by AI verification: upload a new photo of the "
                    "same spot that shows no damage", 403)
    if "status" in data and data["status"] not in db.STATUSES:
        return _bad(f"status must be one of {db.STATUSES}")
    if "damage_type" in data and data["damage_type"] not in db.DAMAGE_TYPES:
        return _bad(f"damage_type must be one of {db.DAMAGE_TYPES}")
    if "severity" in data and data["severity"] not in db.SEVERITIES:
        return _bad(f"severity must be one of {db.SEVERITIES}")
    if not db.get_event(event_id):
        return _bad("not found", 404)
    return jsonify(db.update_event(event_id, data))


# --------------------------------------------------------------------------
# Statistics and priority
# --------------------------------------------------------------------------
@app.route("/api/stats")
def stats():
    events = _events_with_priority({**_filters(), "include_repaired": "1"})
    by_type = Counter(e["damage_type"] for e in events)
    by_sev = Counter(e["severity"] for e in events)
    by_status = Counter(e["status"] for e in events)
    by_source = Counter(e["data_source"] for e in events)
    open_ev = [e for e in events if e["status"] != "Repaired"]
    by_area = Counter(e["area"] for e in open_ev)

    # weekly trend for the last 12 weeks
    today = datetime.now().date()
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=11)
    weeks = [(start + timedelta(weeks=i)) for i in range(12)]
    trend = Counter()
    for e in events:
        d = datetime.strptime(e["timestamp"][:10], "%Y-%m-%d").date()
        wk = d - timedelta(days=d.weekday())
        if wk >= start:
            trend[wk] += 1

    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    return jsonify({
        "total": len(events),
        "open": len(open_ev),
        "repaired": by_status.get("Repaired", 0),
        "high_open": sum(1 for e in open_ev if e["severity"] == "High"),
        "critical": sum(1 for e in open_ev if e["priority_level"] == "Critical"),
        "last_7_days": sum(1 for e in events if e["timestamp"] >= since),
        "avg_confidence": round(sum(e["confidence"] for e in events) / len(events), 3) if events else 0,
        "by_type": {t: by_type.get(t, 0) for t in db.DAMAGE_TYPES},
        "by_severity": {s: by_sev.get(s, 0) for s in db.SEVERITIES},
        "by_status": {s: by_status.get(s, 0) for s in db.STATUSES},
        "by_source": {s: by_source.get(s, 0) for s in db.DATA_SOURCES},
        "by_area": dict(by_area.most_common()),
        "weekly_trend": {"labels": [w.strftime("%d %b") for w in weeks],
                         "counts": [trend.get(w, 0) for w in weeks]},
    })


@app.route("/api/repairs")
def repairs():
    return jsonify({"repairs": db.repair_history()})


@app.route("/api/priority")
def priority_list():
    limit = request.args.get("limit", 10, type=int)
    events = [e for e in _events_with_priority(_filters()) if e["status"] != "Repaired"]
    events.sort(key=lambda e: e["priority"], reverse=True)
    return jsonify({"priority": events[:limit]})


# --------------------------------------------------------------------------
# Image upload + detection
# --------------------------------------------------------------------------
@app.route("/api/detect", methods=["POST"])
def detect_upload():
    f = request.files.get("image")
    if not f or not f.filename:
        return _bad("attach an image in the 'image' field")
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED_EXT:
        return _bad(f"unsupported file type {ext}; use {sorted(ALLOWED_EXT)}")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    stem = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    raw_path = os.path.join(UPLOAD_DIR, stem + ext)
    f.save(raw_path)
    try:
        img = detector.load_image(raw_path)
    except Exception:
        os.remove(raw_path)
        return _bad("could not read the image file")

    # Location: photo GPS (EXIF) first, then the device GPS / point picked on the map.
    exif = detector.read_exif_gps(raw_path)
    gps, location_source = None, None
    if exif:
        gps, location_source = (exif["lat"], exif["lon"]), "photo GPS (EXIF)"
    else:
        try:
            gps = (float(request.form["latitude"]), float(request.form["longitude"]))
            location_source = request.form.get("location_source") or "picked on map"
        except (KeyError, ValueError):
            gps = None
    result = detector.detect(img)  # the detector sees the original photo
    # Privacy: from here on only a copy with faces and number plates blurred is kept, saved as a new
    # JPEG without the photo's EXIF data (GPS, phone model). The original file is deleted.
    img, result["privacy_blurred"] = privacy_blur.blur(img)
    photo_rel = f"uploads/{stem}.jpg"
    photo_path = os.path.join(BASE_DIR, "static", photo_rel)
    img.save(photo_path, "JPEG", quality=90)
    if os.path.abspath(raw_path) != os.path.abspath(photo_path):
        os.remove(raw_path)
    ann_rel = f"uploads/{stem}_annotated.jpg"
    detector.annotate(img, result["detections"], os.path.join(BASE_DIR, "static", ann_rel))

    saved, auto_repaired = [], []
    save = request.form.get("save", "true").lower() != "false"
    if save and not gps:
        return _bad("no location: this photo has no GPS. Use 'Use my current location' or click the map, then upload again")
    dets = result["detections"]
    target = None  # the hazard an official asked to re-check with "Verify repair"
    if request.form.get("verify_hazard_id", "").strip().isdigit():
        target = db.get_event(int(request.form["verify_hazard_id"]))
        if target and target["status"] == "Repaired":
            target = None
    nearby = db.open_hazards_near(gps[0], gps[1]) if gps else []
    if target and target["id"] not in [h["id"] for h in nearby]:
        nearby.append({**target, "distance_m": round(db.haversine_m(gps[0], gps[1], target["latitude"],
                                                                     target["longitude"]), 1)})
    if nearby:
        # This photo is of a spot that already has an open report, so it is most likely a re-check
        # (is it fixed yet?). Weak hits here are what a fresh repair patch looks like to the model, so
        # they are shown but neither saved as new hazards nor allowed to keep the old hazard open.
        confident = [d for d in dets if d["confidence"] >= db.REPAIR_CONF]
        result["ignored_low_confidence"] = [d for d in dets if d["confidence"] < db.REPAIR_CONF]
    else:
        confident = dets
    result["repair_conf"] = db.REPAIR_CONF

    if save:
        for d in confident:
            ev, merged = db.insert_event({
                "image_name": f.filename, "latitude": gps[0], "longitude": gps[1],
                "damage_type": d["damage_type"], "severity": d["severity"], "confidence": d["confidence"],
                "image_path": photo_rel, "annotated_path": ann_rel,
                "data_source": "upload", "notes": f"Detected by {result['engine_label']} ({location_source})",
            })
            saved.append({"id": ev["id"], "merged_with_existing": merged})

        # Which open hazards does this photo show as fixed?
        if target:
            # "Verify repair" on one hazard: it is fixed if the photo no longer shows THAT damage,
            # even if it shows some other, unrelated damage (which was saved above as a new report).
            fixed = [h for h in nearby if h["id"] == target["id"]
                     and not any(db.same_damage(d["damage_type"], h["damage_type"]) for d in confident)]
        elif not confident:
            fixed = nearby  # an ordinary upload with no real damage: everything within the radius is fixed
        else:
            fixed = []
        if fixed and not auth.is_official():
            result["repair_needs_official"] = True  # citizens can't close hazards; an official must verify
            result["looks_repaired"] = [{"id": h["id"], "damage_type": h["damage_type"]} for h in fixed]
        elif fixed:
            # AI repair verification: marked Repaired and removed from the map (kept in history).
            method = f"AI photo verification - {result['engine_label']}: " + (
                "no damage found" if not dets else f"no damage above {int(db.REPAIR_CONF * 100)}% confidence")
            for h in fixed:
                db.mark_repaired(h["id"], photo_rel, method)
                auto_repaired.append({"id": h["id"], "damage_type": h["damage_type"],
                                      "area": h["area"], "distance_m": h["distance_m"]})
        elif not confident and not dets and not auth.is_official():
            result["repair_needs_official"] = True
    result["auto_repaired"] = auto_repaired
    result["verify_radius_m"] = db.VERIFY_RADIUS_M
    try:
        storage.save(photo_rel)
        storage.save(ann_rel)
    except Exception as exc:  # keep the record; the photo stays on this server's disk for now
        app.logger.error("photo upload to %s failed: %s", storage.label(), exc)
    return jsonify({**result, "annotated_image": "/media/" + ann_rel,
                    "location": gps, "location_source": location_source if gps else None,
                    "saved": saved})


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------
EXPORT_COLS = ["id", "image_name", "latitude", "longitude", "area", "damage_type", "severity",
               "confidence", "timestamp", "last_reported", "status", "report_count", "priority", "priority_level",
               "data_source", "bus_id", "image_path", "notes"]


@app.route("/api/export.csv")
def export_csv():
    events = _events_with_priority(_filters())
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLS, extrasaction="ignore")
    w.writeheader()
    w.writerows(events)
    name = f"road_damage_{datetime.now():%Y%m%d_%H%M}.csv"
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.route("/api/export.geojson")
def export_geojson():
    events = _events_with_priority(_filters())
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature",
         "geometry": {"type": "Point", "coordinates": [e["longitude"], e["latitude"]]},
         "properties": {k: e.get(k) for k in EXPORT_COLS if k not in ("latitude", "longitude")}}
        for e in events]}
    name = f"road_damage_{datetime.now():%Y%m%d_%H%M}.geojson"
    resp = jsonify(fc)
    resp.headers["Content-Disposition"] = f"attachment; filename={name}"
    return resp


@app.route("/api/photo-gps", methods=["POST"])
def photo_gps():
    """Read the GPS location stored inside a photo (EXIF), without saving anything."""
    f = request.files.get("image")
    if not f:
        return _bad("attach an image in the 'image' field")
    return jsonify({"gps": detector.read_exif_gps(f.stream)})


@app.route("/api/meta")
def meta():
    return jsonify({"damage_types": db.DAMAGE_TYPES, "severities": db.SEVERITIES,
                    "statuses": db.STATUSES, "data_sources": db.DATA_SOURCES,
                    "areas": db.all_areas(), "detector": detector.engine_info(),
                    "map_center": [12.9716, 77.5946], "verify_radius_m": db.VERIFY_RADIUS_M,
                    "repair_conf": db.REPAIR_CONF, "heic_supported": detector.HEIC_SUPPORTED})


@app.errorhandler(413)
def too_large(_):
    return _bad("image too large (max 16 MB)", 413)


ensure_sample_data()
auth.init_users()
# re-label old records that got a wrong Bengaluru area name (runs in the background)
import threading  # noqa: E402
threading.Thread(target=db.fix_far_areas, daemon=True).start()


def _lan_ip():
    """The laptop's Wi-Fi IP address (what the phone must open)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no data is sent; just picks the outgoing network
        return s.getsockname()[0]
    except OSError:
        return "<this-laptop-IP>"
    finally:
        s.close()

if __name__ == "__main__":
    import sys
    port = int(os.environ.get("PORT", 5000))
    ssl = None
    if "--https" in sys.argv:
        # Phones only share their GPS with https pages. 'adhoc' makes a self-signed certificate
        # (needs: pip install cryptography). Accept the browser warning once on the phone.
        ssl = "adhoc"
        try:
            import cryptography  # noqa: F401
        except ImportError:
            sys.exit("  --https needs one more package. Run:  pip install cryptography")
    scheme = "https" if ssl else "http"
    info = detector.engine_info()
    print(f"\n  Detector: {info['label']}" + (f"  ({info['reason']})" if info.get("reason") else ""))
    print(f"  Python:   {sys.executable}")
    print(f"  Database: {db.backend_label()}    Photos: {storage.label()}")
    print(f"  Road Damage Dashboard running at  {scheme}://127.0.0.1:{port}")
    if ssl:
        print(f"  On your phone (same Wi-Fi) open  {scheme}://{_lan_ip()}:{port}/phone")
        print("  (tap 'Advanced' -> 'Proceed' on the certificate warning)\n")
    app.run(host="0.0.0.0", port=port, debug=False, ssl_context=ssl)
