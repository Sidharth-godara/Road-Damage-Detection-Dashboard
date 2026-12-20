"""
Automated tests for the report's test cases (Table 8.1) plus the added features.
Run:  python -m pytest -q
"""
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RDD_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["RDD_DETECTOR"] = "heuristic"
os.environ["RDD_GEOCODE"] = "0"  # no internet calls in tests

import numpy as np  # noqa: E402
import pytest  # noqa: E402

import app as app_module  # noqa: E402
import auth  # noqa: E402
import sample_data  # noqa: E402
import storage  # noqa: E402
import database as db  # noqa: E402
from sample_data import make_synthetic_image  # noqa: E402


UPLOADS = os.path.join(ROOT, "static", "uploads")


@pytest.fixture(scope="module", autouse=True)
def clean_uploads():
    """Remove images that the upload tests write to static/uploads."""
    before = set(os.listdir(UPLOADS)) if os.path.isdir(UPLOADS) else set()
    yield
    for f in set(os.listdir(UPLOADS)) - before if os.path.isdir(UPLOADS) else []:
        os.remove(os.path.join(UPLOADS, f))


@pytest.fixture()
def client():
    """Logged in as the demo official (can change status / verify repairs)."""
    c = app_module.app.test_client()
    c.post("/admin/login", data={"username": "admin", "password": "admin123"})
    return c


@pytest.fixture()
def anon():
    return app_module.app.test_client()


def test_tc01_dashboard_loads(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b'id="map"' in r.data


def test_tc02_records_json(client):
    r = client.get("/api/detections")
    assert r.is_json and r.json["count"] >= 100
    rec = r.json["detections"][0]
    for f in ("id", "image_name", "latitude", "longitude", "damage_type", "severity",
              "confidence", "timestamp", "image_path", "data_source"):
        assert f in rec  # Table 6.1 fields


def test_tc03_tc04_coordinates_in_bengaluru(client):
    for e in client.get("/api/detections").json["detections"]:
        assert 12.7 < e["latitude"] < 13.2 and 77.4 < e["longitude"] < 77.9


def test_tc05_severity_values(client):
    sev = {e["severity"] for e in client.get("/api/detections").json["detections"]}
    assert sev <= set(db.SEVERITIES)


def test_tc07_stats_consistent(client):
    s = client.get("/api/stats").json
    assert s["total"] == sum(s["by_type"].values()) == sum(s["by_severity"].values())


def test_tc08_filter_by_type(client):
    r = client.get("/api/detections?type=Pothole").json
    assert r["count"] > 0 and all(e["damage_type"] == "Pothole" for e in r["detections"])
    s = client.get("/api/stats?type=Pothole").json
    assert s["open"] == r["count"]  # map shows open hazards; stats also count repaired ones
    assert s["total"] == client.get("/api/detections?type=Pothole&include_repaired=1").json["count"]


def test_tc09_filter_by_severity(client):
    r = client.get("/api/detections?severity=High,Medium").json
    assert all(e["severity"] in ("High", "Medium") for e in r["detections"])


def test_tc10_record_without_image(client):
    ev, _ = db.insert_event({"latitude": 12.95, "longitude": 77.6, "damage_type": "Pothole",
                             "severity": "Low", "confidence": 0.7}, merge_duplicates=False)
    r = client.get(f"/api/detections/{ev['id']}")
    assert r.status_code == 200 and r.json["image_path"] is None


def test_post_live_record_and_duplicate_merge(client):
    body = {"latitude": 12.9001, "longitude": 77.5001, "damage_type": "Pothole", "severity": "Medium",
            "confidence": 0.8, "data_source": "live_sensor", "bus_id": "TEST-BUS"}
    r1 = client.post("/api/detections", json=body)
    assert r1.status_code == 201
    body.update(latitude=12.90012, severity="High")  # ~1-2 m away -> same hazard
    r2 = client.post("/api/detections", json=body)
    assert r2.status_code == 200 and r2.json["merged_with_existing"]
    assert r2.json["detection"]["report_count"] == 2 and r2.json["detection"]["severity"] == "High"


def test_invalid_record_rejected(client):
    assert client.post("/api/detections", json={"latitude": "x"}).status_code == 400
    assert client.post("/api/detections", json={"latitude": 1, "longitude": 1,
                                                 "damage_type": "Banana"}).status_code == 400


def test_manual_repaired_is_blocked(client):
    eid = client.get("/api/priority?limit=1").json["priority"][0]["id"]
    assert client.patch(f"/api/detections/{eid}", json={"status": "Repaired"}).status_code == 403
    assert client.patch(f"/api/detections/{eid}", json={"status": "In Progress"}).status_code == 200
    assert client.patch(f"/api/detections/{eid}", json={"status": "Bogus"}).status_code == 400
    assert client.patch(f"/api/detections/{eid}", json={"damage_type": "Pothole"}).status_code == 200
    assert client.patch(f"/api/detections/{eid}", json={"damage_type": "Banana"}).status_code == 400
    assert client.delete(f"/api/detections/{eid}").status_code == 405  # nobody can delete hazards


def test_priority_sorted(client):
    p = [e["priority"] for e in client.get("/api/priority?limit=20").json["priority"]]
    assert p == sorted(p, reverse=True) and all(0 <= x <= 100 for x in p)


def test_upload_detects_pothole(client):
    img, _ = make_synthetic_image("Pothole", seed=999)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    buf.seek(0)
    r = client.post("/api/detect", data={"image": (buf, "pothole.jpg"), "latitude": "12.97",
                                         "longitude": "77.60"}, content_type="multipart/form-data")
    assert r.status_code == 200, r.json
    assert any(d["damage_type"] == "Pothole" for d in r.json["detections"])
    assert r.json["saved"]
    img = client.get(r.json["annotated_image"])  # served at /media/... to logged-in users
    assert img.status_code == 200 and img.mimetype == "image/jpeg"


def test_upload_requires_location(client):
    img, _ = make_synthetic_image("Pothole", seed=998)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    buf.seek(0)
    r = client.post("/api/detect", data={"image": (buf, "p.jpg")}, content_type="multipart/form-data")
    assert r.status_code == 400


def test_exports(client):
    csv_r = client.get("/api/export.csv?severity=High")
    assert csv_r.status_code == 200 and csv_r.data.startswith(b"id,image_name")
    gj = client.get("/api/export.geojson").json
    assert gj["type"] == "FeatureCollection" and gj["features"]


def _upload(client, img, lat, lon, name="photo.jpg"):
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    buf.seek(0)
    return client.post("/api/detect", data={"image": (buf, name), "latitude": str(lat), "longitude": str(lon)},
                       content_type="multipart/form-data")


def test_ai_verifies_repair_with_clean_photo(client):
    from sample_data import make_clean_road_image
    ev, _ = db.insert_event({"latitude": 12.8800, "longitude": 77.5500, "damage_type": "Pothole",
                             "severity": "High", "confidence": 0.9}, merge_duplicates=False)
    far, _ = db.insert_event({"latitude": 12.8810, "longitude": 77.5500, "damage_type": "Pothole",
                              "severity": "High", "confidence": 0.9}, merge_duplicates=False)  # ~110 m away
    # photo still shows damage -> not repaired
    dmg, _ = make_synthetic_image("Pothole", seed=4242)
    r = _upload(client, dmg, 12.88005, 77.55)
    assert r.json["detections"] and not r.json["auto_repaired"]
    assert db.get_event(ev["id"])["status"] != "Repaired"
    # clean photo of the same spot (~6 m away) -> AI marks it repaired
    r = _upload(client, make_clean_road_image(1), 12.88005, 77.55)
    assert r.json["detections"] == []
    assert ev["id"] in [h["id"] for h in r.json["auto_repaired"]]
    assert far["id"] not in [h["id"] for h in r.json["auto_repaired"]]
    assert db.get_event(ev["id"])["status"] == "Repaired" and db.get_event(ev["id"])["repair_image"]
    ids_on_map = [e["id"] for e in client.get("/api/detections").json["detections"]]
    assert ev["id"] not in ids_on_map and far["id"] in ids_on_map
    assert ev["id"] in [e["id"] for e in client.get("/api/repairs").json["repairs"]]


def _fake_detect(monkeypatch, dets):
    """Make the detector return these detections (damage_type, confidence) for the next uploads."""
    import detector
    monkeypatch.setattr(detector, "detect", lambda img: {
        "engine": "test", "engine_label": "test detector", "width": img.size[0], "height": img.size[1],
        "detections": [{"damage_type": t, "confidence": c, "severity": "Low", "bbox": [10, 10, 60, 60]}
                       for t, c in dets]})


def _upload_form(client, data):
    from sample_data import make_clean_road_image
    buf = io.BytesIO()
    make_clean_road_image(3).save(buf, "JPEG")
    buf.seek(0)
    return client.post("/api/detect", data={"image": (buf, "fixed.jpg"), **data}, content_type="multipart/form-data")


def test_repaired_patch_with_weak_detections_closes_hazard(client, monkeypatch):
    """A repaired spot often gives weak hits (patch seams). They must not become a new hazard."""
    ev, _ = db.insert_event({"latitude": 12.8900, "longitude": 77.5600, "damage_type": "Pothole",
                             "severity": "High", "confidence": 0.9}, merge_duplicates=False)
    before = db.count_events()
    _fake_detect(monkeypatch, [("Rough Road", 0.31), ("Longitudinal Crack", 0.27)])
    r = _upload_form(client, {"latitude": "12.89003", "longitude": "77.56"})
    assert r.status_code == 200, r.json
    assert r.json["saved"] == [] and len(r.json["ignored_low_confidence"]) == 2
    assert ev["id"] in [h["id"] for h in r.json["auto_repaired"]]
    assert db.get_event(ev["id"])["status"] == "Repaired"
    assert db.count_events() == before  # no new hazard was created


def test_clean_road_with_weak_detection_is_not_a_hazard(client, monkeypatch):
    """A clean road where the model sees a weak 'pothole' in the roadside grass: nothing is saved."""
    before = db.count_events()
    _fake_detect(monkeypatch, [("Pothole", 0.38)])
    r = _upload_form(client, {"latitude": "12.6000", "longitude": "77.9000"})
    assert r.json["detections"] == [] and r.json["saved"] == []
    assert len(r.json["ignored_low_confidence"]) == 1 and db.count_events() == before


def test_confident_detection_away_from_hazards_is_reported(client, monkeypatch):
    _fake_detect(monkeypatch, [("Pothole", 0.6)])
    r = _upload_form(client, {"latitude": "12.6100", "longitude": "77.9100"})
    assert len(r.json["saved"]) == 1 and not r.json["ignored_low_confidence"]


def test_damage_still_there_keeps_hazard_open(client, monkeypatch):
    ev, _ = db.insert_event({"latitude": 12.8950, "longitude": 77.5650, "damage_type": "Pothole",
                             "severity": "High", "confidence": 0.9}, merge_duplicates=False)
    _fake_detect(monkeypatch, [("Pothole", 0.8)])
    r = _upload_form(client, {"latitude": "12.8950", "longitude": "77.5650", "verify_hazard_id": str(ev["id"])})
    assert not r.json["auto_repaired"] and r.json["saved"][0]["merged_with_existing"]
    assert db.get_event(ev["id"])["status"] != "Repaired"
    assert db.get_event(ev["id"])["report_count"] == 2


def test_verify_repair_closes_target_even_with_other_damage(client, monkeypatch):
    """Pothole fixed, but a separate crack is visible: pothole closes, crack becomes its own report."""
    ev, _ = db.insert_event({"latitude": 12.9000, "longitude": 77.5700, "damage_type": "Pothole",
                             "severity": "High", "confidence": 0.9}, merge_duplicates=False)
    _fake_detect(monkeypatch, [("Transverse Crack", 0.7)])
    r = _upload_form(client, {"latitude": "12.9000", "longitude": "77.5700", "verify_hazard_id": str(ev["id"])})
    assert [h["id"] for h in r.json["auto_repaired"]] == [ev["id"]]
    assert len(r.json["saved"]) == 1 and not r.json["saved"][0]["merged_with_existing"]
    assert db.get_event(r.json["saved"][0]["id"])["damage_type"] == "Transverse Crack"


def test_citizen_repaired_photo_creates_no_hazard(anon, monkeypatch):
    ev, _ = db.insert_event({"latitude": 12.9050, "longitude": 77.5750, "damage_type": "Pothole",
                             "severity": "High", "confidence": 0.9}, merge_duplicates=False)
    anon.post("/register", data={"agree": "1", "username": "fixwatcher", "password": "citizen-pass-1"})
    assert anon.get("/api/me").json["user"]["role"] == "citizen"
    before = db.count_events()
    _fake_detect(monkeypatch, [("Rough Road", 0.35)])
    r = _upload_form(anon, {"latitude": "12.9050", "longitude": "77.5750"})
    assert r.status_code == 200, r.json
    assert r.json["saved"] == [] and r.json["repair_needs_official"]
    assert r.json["looks_repaired"][0]["id"] == ev["id"]
    assert db.get_event(ev["id"])["status"] != "Repaired" and db.count_events() == before


def test_exif_gps_is_used(client):
    from PIL import Image
    img, _ = make_synthetic_image("Pothole", seed=77)
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (12.0, 58.0, 30.5), 3: "E", 4: (77.0, 35.0, 40.2)}
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    buf.seek(0)
    gps = client.post("/api/photo-gps", data={"image": (io.BytesIO(buf.getvalue()), "g.jpg")},
                      content_type="multipart/form-data").json["gps"]
    assert abs(gps["lat"] - 12.975139) < 1e-5 and abs(gps["lon"] - 77.594500) < 1e-5
    r = client.post("/api/detect", data={"image": (buf, "g.jpg"), "latitude": "1", "longitude": "1"},
                    content_type="multipart/form-data").json
    assert r["location_source"] == "photo GPS (EXIF)" and abs(r["location"][0] - 12.975139) < 1e-5


# ---------------- login + phone sensor mode ----------------
def test_pages_need_login(anon):
    for page in ("/phone",):
        r = anon.get(page)
        assert r.status_code == 302 and "/login" in r.headers["Location"]
    home = anon.get("/")  # visitors see the citizen login page, not the dashboard
    assert home.status_code == 200 and b'id="map"' not in home.data and b"Citizen login" in home.data
    assert b'action="/login"' in home.data  # the home page's form posts to /login (posting to / is not allowed)
    assert anon.get("/login").status_code == 200
    assert anon.get("/admin/login").status_code == 200


def test_citizen_login_and_limits(anon):
    r = anon.post("/login", data={"username": "citizen", "password": "citizen123"})
    assert r.status_code == 302
    assert anon.get("/").status_code == 200
    assert anon.get("/api/me").json["user"]["role"] == "citizen"
    eid = anon.get("/api/detections").json["detections"][0]["id"]
    assert anon.patch(f"/api/detections/{eid}", json={"status": "In Progress"}).status_code == 403


def test_wrong_password_and_wrong_page(anon):
    r = anon.post("/login", data={"username": "citizen", "password": "nope"})
    assert b"Wrong username or password" in r.data
    r = anon.post("/login", data={"username": "admin", "password": "admin123"})
    assert b"Official login" in r.data  # officials must use /admin/login
    assert anon.get("/api/me").json["user"] is None


def test_register_citizen(anon):
    r = anon.post("/register", data={"agree": "1", "username": "ravi", "password": "secret12", "full_name": "Ravi"})
    assert r.status_code == 302
    assert anon.get("/api/me").json["user"] == {"username": "ravi", "role": "citizen", "name": "Ravi"}
    assert anon.post("/register", data={"agree": "1", "username": "ravi", "password": "secret12"}).status_code == 200  # taken


def test_logout(client):
    assert client.get("/api/me").json["user"]["role"] == "official"
    client.get("/logout")
    assert client.get("/api/me").json["user"] is None


def test_phone_page_and_phone_report(client):
    r = client.get("/phone")
    assert r.status_code == 200 and b"phone.js" in r.data
    body = {"latitude": 12.9352, "longitude": 77.6245, "damage_type": "Pothole", "severity": "High",
            "confidence": 0.9, "data_source": "live_sensor", "bus_id": "Phone-1",
            "notes": "Phone IMU jolt 9.1 m/s2"}
    # on your own computer with no RDD_SENSOR_KEY, the sensor endpoint stays open for the bus simulator
    r = app_module.app.test_client().post("/api/detections", json=body)
    assert r.status_code in (200, 201) and r.json["detection"]["data_source"] == "live_sensor"


def test_repeat_report_updates_last_reported(client):
    body = {"latitude": 12.9500, "longitude": 77.5800, "damage_type": "Pothole", "severity": "Low",
            "confidence": 0.6, "data_source": "live_sensor", "bus_id": "Phone-1",
            "timestamp": "2026-01-01 08:00:00"}
    first = client.post("/api/detections", json=body).json["detection"]
    assert first["last_reported"] == "2026-01-01 08:00:00"
    second = client.post("/api/detections", json={**body, "timestamp": "2026-12-02 10:30:00", "bus_id": "Phone-2"}).json
    assert second["merged_with_existing"]
    d = second["detection"]
    assert d["timestamp"] == "2026-01-01 08:00:00"        # first seen kept
    assert d["last_reported"] == "2026-12-02 10:30:00"    # latest report shown
    assert d["bus_id"] == "Phone-2" and d["report_count"] == 2


def test_area_name_far_from_bengaluru(client):
    # inside Bengaluru -> nearby locality
    assert db.nearest_area(12.9360, 77.6250) == "Koramangala"
    # near Mumbai -> NOT a Bengaluru name (offline in tests, so the coordinates are shown)
    r = client.post("/api/detections", json={"latitude": 19.0760, "longitude": 72.8777,
                    "damage_type": "Pothole", "severity": "High", "data_source": "live_sensor"})
    assert r.json["detection"]["area"].startswith("Outside Bengaluru")


# ---------------- security (real deployment) ----------------
SENSOR_BODY = {"latitude": 12.9612, "longitude": 77.6412, "damage_type": "Pothole", "severity": "Low",
               "confidence": 0.7, "data_source": "live_sensor", "bus_id": "KEY-BUS"}


def test_api_needs_login(anon):
    for path in ("/api/detections", "/api/stats", "/api/priority", "/api/repairs", "/api/meta",
                 "/api/export.csv", "/api/export.geojson"):
        assert anon.get(path).status_code == 401, path
    img = io.BytesIO()
    make_synthetic_image("Pothole", seed=1)[0].save(img, "JPEG")
    img.seek(0)
    r = anon.post("/api/detect", data={"image": (img, "x.jpg"), "latitude": "12.97", "longitude": "77.59"},
                  content_type="multipart/form-data")
    assert r.status_code == 401
    assert anon.get("/api/me").status_code == 200  # still open


def test_online_sensor_needs_key(anon, monkeypatch):
    monkeypatch.setenv("RDD_ONLINE", "1")
    monkeypatch.setenv("RDD_SENSOR_KEY", "bus-key-123")
    assert anon.post("/api/detections", json=SENSOR_BODY).status_code == 401
    assert anon.post("/api/detections", json=SENSOR_BODY, headers={"X-API-Key": "wrong"}).status_code == 401
    r = anon.post("/api/detections", json=SENSOR_BODY, headers={"X-API-Key": "bus-key-123"})
    assert r.status_code in (200, 201)
    # the key only allows adding sensor data, not reading or changing records
    assert anon.get("/api/detections", headers={"X-API-Key": "bus-key-123"}).status_code == 401


def test_online_sensor_closed_without_key(anon, monkeypatch):
    monkeypatch.setenv("RDD_ONLINE", "1")
    monkeypatch.delenv("RDD_SENSOR_KEY", raising=False)
    assert anon.post("/api/detections", json=SENSOR_BODY).status_code == 401


def test_demo_accounts_removed_online_and_env_admin(anon, monkeypatch):
    monkeypatch.setenv("RDD_ONLINE", "1")
    monkeypatch.delenv("RDD_DEMO_USERS", raising=False)
    monkeypatch.setenv("RDD_ADMIN_USERNAME", "officer1")
    monkeypatch.setenv("RDD_ADMIN_PASSWORD", "long-secret-pass")
    try:
        auth.init_users()
        assert auth.get_user("admin") is None and auth.get_user("citizen") is None
        assert b"admin123" not in anon.get("/admin/login").data
        r = anon.post("/admin/login", data={"username": "officer1", "password": "long-secret-pass"})
        assert r.status_code == 302
        assert anon.get("/api/me").json["user"]["role"] == "official"
    finally:
        monkeypatch.setenv("RDD_DEMO_USERS", "1")
        auth.init_users()  # bring the demo accounts back for the other tests


def test_short_env_admin_password_is_refused(monkeypatch):
    monkeypatch.setenv("RDD_ADMIN_USERNAME", "weakboss")
    monkeypatch.setenv("RDD_ADMIN_PASSWORD", "short")
    auth.init_users()
    assert auth.get_user("weakboss") is None


def test_wrong_passwords_are_rate_limited(anon):
    auth.reset_limits()
    try:
        for _ in range(auth.LIMITS["login_fail"][0]):
            anon.post("/login", data={"username": "citizen", "password": "nope"})
        r = anon.post("/login", data={"username": "citizen", "password": "citizen123"})
        assert r.status_code == 429  # even the right password waits until the window passes
    finally:
        auth.reset_limits()


def test_uploads_are_rate_limited(client):
    auth.reset_limits()
    try:
        for _ in range(auth.LIMITS["upload"][0]):
            auth.hit("upload", "user:admin")
        assert client.post("/api/detections", json=SENSOR_BODY).status_code == 429
    finally:
        auth.reset_limits()


# ---------------- permanent storage ----------------
def _upload_photo(c, seed=7, lat="12.9611"):
    img, _ = make_synthetic_image("Pothole", seed=seed)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    buf.seek(0)
    return c.post("/api/detect", data={"image": (buf, "p.jpg"), "latitude": lat, "longitude": "77.5222"},
                  content_type="multipart/form-data")


def test_photos_need_login(client, anon):
    r = _upload_photo(client, seed=31)
    path = r.json["annotated_image"]
    assert client.get(path).status_code == 200
    assert anon.get(path).status_code == 401
    assert anon.get(path.replace("/media/", "/static/")).status_code == 401
    assert client.get("/media/../app.py").status_code == 404
    assert client.get("/media/templates/index.html").status_code == 404


class FakeS3:
    """Stands in for boto3 so the bucket code can be tested offline."""
    def __init__(self):
        self.objects = {}

    def upload_file(self, local, bucket, key, ExtraArgs=None):
        with open(local, "rb") as f:
            self.objects[(bucket, key)] = (f.read(), ExtraArgs["ContentType"])

    def get_object(self, Bucket, Key):
        data, ctype = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(data), "ContentType": ctype}


def test_photos_go_to_bucket(client, monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(storage, "BUCKET", "road-photos")
    monkeypatch.setattr(storage, "_client", fake)
    r = _upload_photo(client, seed=32, lat="12.9811")  # a new spot, so it is not merged
    assert r.status_code == 200 and r.json["saved"]
    rel = r.json["annotated_image"][len("/media/"):]
    assert ("road-photos", rel) in fake.objects
    assert not os.path.exists(os.path.join(ROOT, "static", rel))  # local copy removed
    ev = client.get(f"/api/detections/{r.json['saved'][0]['id']}").json
    assert ("road-photos", ev["image_path"]) in fake.objects
    img = client.get(r.json["annotated_image"])
    assert img.status_code == 200 and img.data == fake.objects[("road-photos", rel)][0]


def test_sample_data_off_online(monkeypatch):
    monkeypatch.delenv("RDD_SAMPLE_DATA", raising=False)
    monkeypatch.setenv("RDD_ONLINE", "1")
    assert not sample_data.sample_data_enabled()
    monkeypatch.setenv("RDD_SAMPLE_DATA", "1")
    assert sample_data.sample_data_enabled()


def test_onnx_nms_keeps_best_box_per_overlap():
    import numpy as np
    import detector
    boxes = np.array([[0, 0, 10, 10], [1, 1, 10, 10], [50, 50, 60, 60]], dtype=np.float32)
    scores = np.array([0.9, 0.8, 0.7], dtype=np.float32)
    assert detector._OnnxYolo._nms(boxes, scores, 0.5).tolist() == [0, 2]


def test_detector_falls_back_without_models():
    import detector
    info = detector.engine_info()
    assert info["engine"] in ("heuristic", "yolo", "onnx")


# ---------------- Manage officials page ----------------
def _csrf(c):
    with c.session_transaction() as s:
        return s.get("csrf")


def test_manage_officials_only_for_officials(anon):
    assert anon.get("/admin/users").status_code == 302  # not logged in -> official login
    anon.post("/login", data={"username": "citizen", "password": "citizen123"})
    assert anon.get("/admin/users").status_code == 403


def test_add_reset_remove_official(client):
    r = client.get("/admin/users")
    assert r.status_code == 200 and b"Manage officials" in r.data
    token = _csrf(client)
    # without the form token nothing happens
    r = client.post("/admin/users", data={"action": "add", "username": "eng12", "password": "strong-pass-1"})
    assert r.status_code == 400 and auth.get_user("eng12") is None
    r = client.post("/admin/users", data={"csrf": token, "action": "add", "username": "eng12",
                                          "full_name": "Ravi Kumar", "password": "short", "role": "official"})
    assert r.status_code == 400 and auth.get_user("eng12") is None
    r = client.post("/admin/users", data={"csrf": token, "action": "add", "username": "eng12",
                                          "full_name": "Ravi Kumar", "password": "strong-pass-1", "role": "official"})
    assert r.status_code == 200 and auth.get_user("eng12")["role"] == "official"

    other = app_module.app.test_client()
    assert other.post("/admin/login", data={"username": "eng12", "password": "strong-pass-1"}).status_code == 302
    assert other.get("/api/me").json["user"]["role"] == "official"

    client.post("/admin/users", data={"csrf": token, "action": "reset", "username": "eng12", "password": "new-strong-pass"})
    fresh = app_module.app.test_client()
    assert fresh.post("/admin/login", data={"username": "eng12", "password": "new-strong-pass"}).status_code == 302

    r = client.post("/admin/users", data={"csrf": token, "action": "delete", "username": "eng12"})
    assert r.status_code == 200 and auth.get_user("eng12") is None
    # the removed official is logged out at once
    assert other.get("/api/me").json["user"] is None
    assert other.get("/api/detections").status_code == 401


def test_cannot_remove_self_or_last_official(client):
    token = (client.get("/admin/users"), _csrf(client))[1]
    r = client.post("/admin/users", data={"csrf": token, "action": "delete", "username": "admin"})
    assert r.status_code == 400 and auth.get_user("admin") is not None


def test_only_main_admin_manages_accounts(client):
    token = (client.get("/admin/users"), _csrf(client))[1]
    client.post("/admin/users", data={"csrf": token, "action": "add", "username": "plainofficer",
                                      "full_name": "Rahul Sharma", "password": "strong-pass-2", "role": "official"})
    o = app_module.app.test_client()
    o.post("/admin/login", data={"username": "plainofficer", "password": "strong-pass-2"})
    assert o.get("/api/me").json["user"]["role"] == "official"
    assert o.get("/admin/users").status_code == 403          # a normal official can't manage accounts
    assert b"Manage officials" not in o.get("/").data         # and doesn't see the button
    assert b"Manage officials" in client.get("/").data         # the main admin does
    with o.session_transaction() as s:
        s["csrf"] = "t"
    r = o.post("/admin/users", data={"csrf": "t", "action": "add", "username": "sneaky",
                                     "password": "strong-pass-3", "role": "official"})
    assert r.status_code == 403 and auth.get_user("sneaky") is None
    client.post("/admin/users", data={"csrf": token, "action": "delete", "username": "plainofficer"})


def test_main_admin_comes_from_settings(monkeypatch):
    monkeypatch.setenv("RDD_ADMIN_USERNAME", "Boss")
    assert auth.super_admin_username() == "boss"


def test_sign_up_is_always_citizen(anon):
    anon.post("/register", data={"agree": "1", "username": "wannabe", "password": "secret123", "role": "official"})
    assert auth.get_user("wannabe")["role"] == "citizen"
    assert anon.get("/admin/users").status_code == 403


# ---------------- Forgot password ----------------
import mailer  # noqa: E402


def test_forgot_password_by_email(anon, monkeypatch):
    auth.reset_limits()
    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, html=None: sent.append((to, text)) or True)
    anon.post("/register", data={"agree": "1", "username": "meena", "password": "first-pass", "email": "Meena@Example.com"})
    anon.get("/logout")
    r = anon.post("/forgot", data={"who": "meena@example.com"})
    assert r.status_code == 200 and b"we've sent it a link" in r.data
    assert sent and sent[0][0] == "meena@example.com"
    link = [w for w in sent[0][1].split() if "/reset/" in w][0]
    path = link[link.index("/reset/"):]
    assert anon.post(path, data={"password": "new-pass-99", "password2": "nope"}).status_code == 200  # mismatch
    r = anon.post(path, data={"password": "new-pass-99", "password2": "new-pass-99"})
    assert b"Password changed" in r.data
    assert anon.get(path).status_code == 400  # one use only
    assert anon.post("/login", data={"username": "meena", "password": "new-pass-99"}).status_code == 302
    # unknown accounts get the same answer and no e-mail
    anon.get("/logout")
    r = anon.post("/forgot", data={"who": "nobody-here"})
    assert b"we've sent it a link" in r.data and len(sent) == 1
    auth.reset_limits()


def test_forgot_never_emails_officials(anon, monkeypatch):
    auth.reset_limits()
    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda *a, **k: sent.append(a) or True)
    auth.set_email("admin", "admin@example.com")
    anon.post("/forgot", data={"who": "admin"})
    assert sent == []
    auth.set_email("admin", None)
    auth.reset_limits()


def test_forgot_without_email_service(anon, monkeypatch):
    monkeypatch.setattr(mailer, "enabled", lambda: False)
    assert b"ask the administrator" in anon.get("/forgot").data


def test_expired_reset_link(anon):
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET reset_hash = ?, reset_expires = ? WHERE username = 'citizen'",
                     (auth._hash_token("old-token"), "2000-01-01 00:00:00"))
    assert anon.get("/reset/old-token").status_code == 400


def test_account_page_email_and_password(anon):
    anon.post("/register", data={"agree": "1", "username": "arjun", "password": "arjun-pass"})
    anon.get("/account")
    with anon.session_transaction() as s:
        token = s["csrf"]
    anon.post("/account", data={"csrf": token, "action": "email", "email": "arjun@example.com"})
    assert auth.get_user("arjun")["email"] == "arjun@example.com"
    r = anon.post("/account", data={"csrf": token, "action": "password", "current": "wrong", "password": "x" * 9})
    assert b"current password is wrong" in r.data
    anon.post("/account", data={"csrf": token, "action": "password", "current": "arjun-pass", "password": "arjun-pass-2"})
    anon.get("/logout")
    assert anon.post("/login", data={"username": "arjun", "password": "arjun-pass-2"}).status_code == 302



# ---------------- Privacy ----------------
import privacy_blur  # noqa: E402


def test_privacy_and_terms_pages_are_public(anon):
    for path in ("/privacy", "/terms"):
        r = anon.get(path)
        assert r.status_code == 200 and b"Privacy policy" in r.data and b"Terms of use" in r.data
    assert b"/privacy" in anon.get("/login").data and b"/privacy" in anon.get("/register").data


def test_sign_up_needs_consent(anon):
    r = anon.post("/register", data={"username": "noconsent", "password": "secret123"})
    assert b"accept the privacy policy" in r.data and auth.get_user("noconsent") is None


def test_uploaded_photo_is_blurred_and_original_removed(client, monkeypatch):
    from PIL import Image
    monkeypatch.setattr(privacy_blur, "find_regions", lambda img: [(100, 100, 200, 160, "plate")])
    img, _ = make_synthetic_image("Pothole", seed=77)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    before = set(os.listdir(UPLOADS))
    r = client.post("/api/detect", data={"image": (buf, "road.png"), "latitude": "12.9911", "longitude": "77.5555"},
                    content_type="multipart/form-data")
    assert r.status_code == 200 and r.json["privacy_blurred"] == 1
    new = set(os.listdir(UPLOADS)) - before
    assert not any(f.endswith(".png") for f in new)            # the original upload is gone
    ev = client.get(f"/api/detections/{r.json['saved'][0]['id']}").json
    assert ev["image_path"].endswith(".jpg")
    stored = Image.open(os.path.join(ROOT, "static", ev["image_path"]))
    assert not stored.getexif()                                  # no EXIF kept
    patch = np.asarray(stored.crop((110, 110, 190, 150)).convert("L"), dtype=float)
    orig = np.asarray(img.crop((110, 110, 190, 150)).convert("L"), dtype=float)
    assert patch.std() < orig.std() or not np.allclose(patch, orig)  # the region was changed


def test_blur_pixelates_region():
    from PIL import Image
    im = Image.effect_noise((300, 200), 80).convert("RGB")
    privacy_blur_find = privacy_blur.find_regions
    try:
        privacy_blur.find_regions = lambda img: [(50, 50, 150, 120, "face")]
        out, n = privacy_blur.blur(im)
    finally:
        privacy_blur.find_regions = privacy_blur_find
    a = np.asarray(out.crop((60, 60, 140, 110)).convert("L"), dtype=float)
    b = np.asarray(im.crop((60, 60, 140, 110)).convert("L"), dtype=float)
    assert n == 1 and a.std() < b.std() / 3


# ---------------- Sign in with Google ----------------
def _google_login(c, monkeypatch, info):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(auth, "google_exchange", lambda code, redirect_uri, verifier: info)
    r = c.get("/auth/google")
    assert r.status_code == 302 and r.location.startswith("https://accounts.google.com/")
    state = r.location.split("state=")[1].split("&")[0]
    return c.get(f"/auth/google/callback?code=abc&state={state}")


def test_google_button_hidden_without_keys(anon, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    assert b"Continue with Google" not in anon.get("/login").data
    assert anon.get("/auth/google").status_code == 302


def test_google_creates_citizen(anon, monkeypatch):
    r = _google_login(anon, monkeypatch, {"sub": "g-111", "email": "priya.k@gmail.com", "email_verified": True,
                                          "name": "Priya K"})
    assert r.status_code == 302
    me = anon.get("/api/me").json["user"]
    assert me["role"] == "citizen" and me["name"] == "Priya K"
    assert auth.get_user(me["username"])["email"] == "priya.k@gmail.com"
    assert b"Continue with Google" in anon.get("/logout", follow_redirects=True).data
    # the same Google account logs in to the same citizen next time
    _google_login(anon, monkeypatch, {"sub": "g-111", "email": "priya.k@gmail.com", "email_verified": True})
    assert anon.get("/api/me").json["user"]["username"] == me["username"]


def test_google_links_existing_citizen_by_email(anon, monkeypatch):
    anon.post("/register", data={"agree": "1", "username": "kiran", "password": "kiran-pass", "email": "kiran@x.com"})
    anon.get("/logout")
    _google_login(anon, monkeypatch, {"sub": "g-222", "email": "Kiran@X.com", "email_verified": True})
    assert anon.get("/api/me").json["user"]["username"] == "kiran"


def test_google_never_logs_in_officials(anon, monkeypatch):
    auth.set_email("admin", "boss@x.com")
    try:
        r = _google_login(anon, monkeypatch, {"sub": "g-333", "email": "boss@x.com", "email_verified": True})
        assert r.status_code == 400 and anon.get("/api/me").json["user"] is None
    finally:
        auth.set_email("admin", None)


def test_google_rejects_bad_state_and_unverified_email(anon, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    anon.get("/auth/google")
    assert anon.get("/auth/google/callback?code=abc&state=forged").status_code == 400
    r = _google_login(anon, monkeypatch, {"sub": "g-444", "email": "x@y.com", "email_verified": False})
    assert r.status_code == 400 and anon.get("/api/me").json["user"] is None


def test_google_redirect_uri_on_render(monkeypatch):
    with app_module.app.test_request_context("/", base_url="http://internal:10000"):
        monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://road-damage.onrender.com/")
        assert auth.google_redirect_uri() == "https://road-damage.onrender.com/auth/google/callback"
        monkeypatch.delenv("RENDER_EXTERNAL_URL")
        monkeypatch.setenv("RDD_ONLINE", "1")
        assert auth.google_redirect_uri() == "https://internal:10000/auth/google/callback"
        monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://x.example/auth/google/callback")
        assert auth.google_redirect_uri() == "https://x.example/auth/google/callback"


def test_admin_test_email(client, monkeypatch):
    client.get("/admin/users")
    token = _csrf(client)
    monkeypatch.setattr(mailer, "enabled", lambda: False)
    r = client.post("/admin/users", data={"csrf": token, "action": "testmail", "email": "me@x.com"})
    assert r.status_code == 400 and b"not set up" in r.data
    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, html=None: sent.append(to) or True)
    r = client.post("/admin/users", data={"csrf": token, "action": "testmail", "email": "me@x.com"})
    assert r.status_code == 200 and sent == ["me@x.com"] and b"Test e-mail sent" in r.data
    monkeypatch.setattr(mailer, "send", lambda *a, **k: False)
    monkeypatch.setattr(mailer, "last_error", "Brevo said 401: Key not found")
    r = client.post("/admin/users", data={"csrf": token, "action": "testmail", "email": "me@x.com"})
    assert r.status_code == 502 and b"Key not found" in r.data


def test_forgot_accepts_email_address(anon, monkeypatch):
    auth.reset_limits()
    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, html=None: sent.append(to) or True)
    _google_login(anon, monkeypatch, {"sub": "g-555", "email": "neha@gmail.com", "email_verified": True})
    anon.get("/logout")
    anon.post("/forgot", data={"who": "NEHA@gmail.com"})
    assert sent == ["neha@gmail.com"]  # Google accounts have their e-mail stored
    auth.reset_limits()



# ---------------- search engines ----------------
def test_home_page_seo_tags(anon, monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://road-damage-dashboard.onrender.com")
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", "abc123")
    html = anon.get("/").data.decode()
    assert "<title>Citizen login - Road Damage Dashboard</title>" in html
    assert 'name="description"' in html and 'name="google-site-verification" content="abc123"' in html
    assert 'property="og:image" content="https://road-damage-dashboard.onrender.com/static/brand/og-image.png"' in html
    assert anon.get("/static/brand/og-image.png").status_code == 200
    assert anon.get("/favicon.ico").status_code == 200
    assert 'name="robots" content="noindex"' in anon.get("/admin/login").data.decode()
    assert 'name="robots" content="noindex"' not in anon.get("/register").data.decode()


def test_robots_and_sitemap(anon, monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://road-damage-dashboard.onrender.com")
    r = anon.get("/robots.txt").data.decode()
    assert "Disallow: /api/" in r and "Disallow: /admin/" in r and "Disallow: /media/" in r
    assert "Sitemap: https://road-damage-dashboard.onrender.com/sitemap.xml" in r
    x = anon.get("/sitemap.xml")
    assert x.mimetype == "application/xml" and b"<loc>https://road-damage-dashboard.onrender.com/</loc>" in x.data
    assert b"/admin" not in x.data


def test_install_on_phone(anon):
    m = anon.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.mimetype == "application/manifest+json"
    assert m.json["start_url"] == "/" and len(m.json["icons"]) == 2
    assert anon.get("/sw.js").status_code == 200
    assert b'rel="manifest"' in anon.get("/").data
