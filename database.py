"""
database.py - storage for road-damage events: SQLite on your own computer, PostgreSQL online.

Set DATABASE_URL (for example the Postgres address from Supabase or Neon) to use PostgreSQL.
Without it, everything goes into the SQLite file road_damage.db as before. The rest of the
code always writes SQLite-style SQL ("?" placeholders); the small wrapper below converts it.

Table `road_events` follows Table 6.1 of the project report (event id, image
name, latitude, longitude, damage type, severity, confidence, timestamp,
image path, data source) plus a few extra columns used by the added features
(area, repair status, repeat-report count, bus id, annotated image).
"""
import atexit
import math
import os
import re
import sqlite3
import threading
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("RDD_DB_PATH", os.path.join(BASE_DIR, "road_damage.db"))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
GREATEST = "GREATEST" if IS_PG else "MAX"  # largest of two values in an UPDATE

DAMAGE_TYPES = [
    "Pothole",
    "Longitudinal Crack",
    "Transverse Crack",
    "Alligator Crack",
    "Damaged Manhole",
    "Broken Speed Bump",
    "Rough Road",
]
SEVERITIES = ["Low", "Medium", "High"]
STATUSES = ["Reported", "In Progress", "Repaired"]
DATA_SOURCES = ["dataset", "upload", "live_sensor"]

# Two reports of the same damage type closer than this are treated as the
# same hazard (the report count goes up instead of adding a new marker).
DUPLICATE_RADIUS_M = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS road_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    image_name     TEXT,
    latitude       REAL NOT NULL,
    longitude      REAL NOT NULL,
    damage_type    TEXT NOT NULL,
    severity       TEXT NOT NULL,
    confidence     REAL NOT NULL,
    timestamp      TEXT NOT NULL,
    image_path     TEXT,
    data_source    TEXT NOT NULL DEFAULT 'dataset',
    area           TEXT,
    status         TEXT NOT NULL DEFAULT 'Reported',
    report_count   INTEGER NOT NULL DEFAULT 1,
    bus_id         TEXT,
    annotated_path TEXT,
    notes          TEXT,
    updated_at     TEXT,
    repaired_at    TEXT,
    repair_image   TEXT,
    repair_method  TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_type ON road_events(damage_type);
CREATE INDEX IF NOT EXISTS idx_events_severity ON road_events(severity);
"""

# Sample Bengaluru localities used for demo coordinates (approximate centres).
# These are PROTOTYPE locations, not the real locations of dataset images.
BENGALURU_AREAS = {
    "MG Road": (12.9756, 77.6050),
    "Koramangala": (12.9352, 77.6245),
    "Indiranagar": (12.9784, 77.6408),
    "Whitefield": (12.9698, 77.7500),
    "Jayanagar": (12.9250, 77.5938),
    "Electronic City": (12.8452, 77.6602),
    "Hebbal": (13.0358, 77.5970),
    "Marathahalli": (12.9591, 77.6974),
    "BTM Layout": (12.9166, 77.6101),
    "Yeshwanthpur": (13.0285, 77.5408),
    "Banashankari": (12.9255, 77.5468),
    "Malleshwaram": (13.0031, 77.5643),
    "Silk Board": (12.9177, 77.6238),
    "KR Puram": (13.0076, 77.6956),
    "Rajajinagar": (12.9910, 77.5525),
    "HSR Layout": (12.9116, 77.6474),
    "Majestic": (12.9767, 77.5713),
    "Bellandur": (12.9260, 77.6762),
}


def get_conn():
    """Use as `with get_conn() as conn:` - commits at the end of the block."""
    if IS_PG:
        return _PgConn()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def backend_label():
    return "PostgreSQL" if IS_PG else f"SQLite ({os.path.basename(DB_PATH)})"


# ---------------- PostgreSQL wrapper (only used when DATABASE_URL is set) ----------------
_pool = None
_pool_lock = threading.Lock()


def _get_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            # prepare_threshold=None: works through Supabase / PgBouncer "transaction" poolers too
            _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=5, open=True,
                                   kwargs={"row_factory": dict_row, "prepare_threshold": None})
            atexit.register(_pool.close)
        return _pool


def _pg_sql(sql):
    """SQLite-style SQL -> PostgreSQL: ? placeholders become %s, LIKE becomes case-insensitive ILIKE."""
    return sql.replace("?", "%s").replace(" LIKE ", " ILIKE ")


def _pg_schema(sql):
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)


class _PgConn:
    """Behaves like a sqlite3 connection for what this project uses: execute, executescript, with-block."""

    def __enter__(self):
        self._cm = _get_pool().connection()
        self._conn = self._cm.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cm.__exit__(*exc)  # commits, or rolls back on an error

    def execute(self, sql, args=()):
        cur = self._conn.cursor()
        cur.execute(_pg_sql(sql), list(args) if args else None)
        return cur

    def executescript(self, sql):
        self._conn.execute(_pg_schema(sql))


def _insert(conn, sql, args):
    """Run an INSERT and return the new row's id."""
    if IS_PG:
        return conn.execute(sql + " RETURNING id", args).fetchone()["id"]
    return conn.execute(sql, args).lastrowid


# Columns added after the first version; added automatically to an older database.
NEW_COLUMNS = {"repaired_at": "TEXT", "repair_image": "TEXT", "repair_method": "TEXT",
               "last_reported": "TEXT"}  # time of the LATEST report at this spot

# A clean photo within this distance of an open hazard verifies it as repaired.
VERIFY_RADIUS_M = 25

# An uploaded photo's detection below this confidence is not counted as damage: it is listed as a
# weak detection but never saved as a hazard, and it can't keep an old hazard open. The model gives
# weak hits like these on clean roads (roadside grass, fences, shadows) and on repaired spots (a
# fresh asphalt patch and its seams), which used to be saved as new hazards.
MIN_CONF = float(os.environ.get("RDD_MIN_CONF", "0.45"))

# Damage types the model often mixes up are treated as the same damage when checking a repair.
DAMAGE_FAMILY = {"Pothole": "hole", "Rough Road": "hole",
                 "Longitudinal Crack": "crack", "Transverse Crack": "crack", "Alligator Crack": "crack",
                 "Damaged Manhole": "manhole", "Broken Speed Bump": "bump"}


def same_damage(type_a, type_b):
    return DAMAGE_FAMILY.get(type_a, type_a) == DAMAGE_FAMILY.get(type_b, type_b)


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        if IS_PG:
            for col, typ in NEW_COLUMNS.items():
                conn.execute(f"ALTER TABLE road_events ADD COLUMN IF NOT EXISTS {col} {typ}")
        else:
            have = {r["name"] for r in conn.execute("PRAGMA table_info(road_events)")}
            for col, typ in NEW_COLUMNS.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE road_events ADD COLUMN {col} {typ}")
        conn.execute("UPDATE road_events SET last_reported = timestamp WHERE last_reported IS NULL")


def haversine_m(lat1, lon1, lat2, lon2):
    """Distance in metres between two GPS points."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# A point closer than this to one of the localities above gets that locality's name.
AREA_RADIUS_M = 5000
GEOCODE = os.environ.get("RDD_GEOCODE", "1") != "0"   # set RDD_GEOCODE=0 to work fully offline
_geo_cache = {}
_geo_last_call = [0.0]


def reverse_geocode(lat, lon):
    """Real place name from OpenStreetMap (Nominatim). Returns None when offline / not found.
    Cached per ~100 m and limited to 1 request per second (Nominatim's usage rule)."""
    if not GEOCODE:
        return None
    key = (round(lat, 3), round(lon, 3))
    if key in _geo_cache:
        return _geo_cache[key]
    import json
    import time
    import urllib.parse
    import urllib.request
    wait = 1.0 - (time.time() - _geo_last_call[0])
    if wait > 0:
        time.sleep(wait)
    _geo_last_call[0] = time.time()
    url = "https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
        {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2", "zoom": 14, "accept-language": "en"})
    req = urllib.request.Request(url, headers={"User-Agent": "RoadDamageDashboard/1.0 (student mini-project)"})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            addr = json.loads(r.read().decode("utf-8")).get("address", {})
    except Exception:
        return None  # offline or blocked: don't cache, try again next time
    local = next((addr[k] for k in ("suburb", "neighbourhood", "quarter", "village", "town", "city_district")
                  if addr.get(k)), None)
    city = next((addr[k] for k in ("city", "town", "county", "state_district", "state") if addr.get(k)), None)
    name = ", ".join(dict.fromkeys(x for x in (local, city) if x)) or None
    _geo_cache[key] = name
    return name


def nearest_area(lat, lon):
    """Area name for a new record: a known Bengaluru locality if within 5 km, otherwise the real
    place name from OpenStreetMap, otherwise 'Outside Bengaluru (lat, lon)'."""
    best = min(BENGALURU_AREAS, key=lambda n: haversine_m(lat, lon, *BENGALURU_AREAS[n]))
    if haversine_m(lat, lon, *BENGALURU_AREAS[best]) <= AREA_RADIUS_M:
        return best
    real = reverse_geocode(lat, lon)
    if real:
        return real
    return f"Outside Bengaluru ({lat:.3f}, {lon:.3f})"


def fix_far_areas():
    """Older versions named every point after the nearest Bengaluru locality, even 1000 km away.
    Re-label those records (photo uploads / phone sensor only, not the sample data)."""
    with get_conn() as conn:
        rows = conn.execute("SELECT id, latitude, longitude, area FROM road_events "
                            "WHERE data_source IN ('upload', 'live_sensor')").fetchall()
    for r in rows:
        if r["area"] in BENGALURU_AREAS and \
                haversine_m(r["latitude"], r["longitude"], *BENGALURU_AREAS[r["area"]]) > AREA_RADIUS_M:
            new = nearest_area(r["latitude"], r["longitude"])
            with get_conn() as conn:
                conn.execute("UPDATE road_events SET area = ? WHERE id = ?", (new, r["id"]))


def all_areas():
    with get_conn() as conn:
        used = {r["area"] for r in conn.execute("SELECT DISTINCT area FROM road_events WHERE area IS NOT NULL")}
    return sorted(set(BENGALURU_AREAS) | used)


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def query_events(filters=None):
    """Return events matching the optional filters as a list of dicts."""
    filters = filters or {}
    sql = "SELECT * FROM road_events WHERE 1=1"
    args = []
    for key, col in (("type", "damage_type"), ("severity", "severity"),
                     ("status", "status"), ("source", "data_source"), ("area", "area")):
        val = filters.get(key)
        if val:
            values = [v for v in str(val).split(",") if v]
            sql += f" AND {col} IN ({','.join('?' * len(values))})"
            args.extend(values)
    if not filters.get("status") and not filters.get("include_repaired"):
        sql += " AND status != 'Repaired'"  # repaired hazards are off the map by default
    if filters.get("from"):
        sql += " AND timestamp >= ?"
        args.append(filters["from"])
    if filters.get("to"):
        sql += " AND timestamp <= ?"
        args.append(filters["to"] + " 23:59:59" if len(filters["to"]) == 10 else filters["to"])
    if filters.get("q"):
        sql += " AND (image_name LIKE ? OR area LIKE ? OR damage_type LIKE ? OR notes LIKE ?)"
        like = f"%{filters['q']}%"
        args.extend([like] * 4)
    sql += " ORDER BY COALESCE(last_reported, timestamp) DESC"
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def get_event(event_id):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM road_events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None


def find_duplicate(lat, lon, damage_type, radius_m=DUPLICATE_RADIUS_M):
    """An unrepaired event of the same type within radius_m, if any."""
    d = radius_m / 111000.0 * 1.5  # cheap bounding box before exact distance
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM road_events WHERE damage_type = ? AND status != 'Repaired' "
            "AND latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ?",
            (damage_type, lat - d, lat + d, lon - d, lon + d)).fetchall()
    best = None
    for r in rows:
        dist = haversine_m(lat, lon, r["latitude"], r["longitude"])
        if dist <= radius_m and (best is None or dist < best[0]):
            best = (dist, dict(r))
    return best[1] if best else None


def insert_event(rec, merge_duplicates=True):
    """
    Insert a record. If an unrepaired hazard of the same type already exists
    within DUPLICATE_RADIUS_M, increase its report count instead.
    Returns (event_dict, merged_flag).
    """
    if merge_duplicates:
        dup = find_duplicate(rec["latitude"], rec["longitude"], rec["damage_type"])
        if dup:
            new_sev = max(dup["severity"], rec["severity"], key=SEVERITIES.index)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE road_events SET report_count = report_count + 1, severity = ?, "
                    f"confidence = {GREATEST}(confidence, ?), updated_at = ?, last_reported = ?, "
                    "bus_id = COALESCE(?, bus_id), notes = COALESCE(?, notes), "
                    "image_path = COALESCE(image_path, ?), annotated_path = COALESCE(annotated_path, ?) "
                    "WHERE id = ?",
                    (new_sev, rec["confidence"], now_str(), rec.get("timestamp") or now_str(),
                     rec.get("bus_id"), rec.get("notes") if rec.get("data_source") == "live_sensor" else None,
                     rec.get("image_path"), rec.get("annotated_path"), dup["id"]))
            return get_event(dup["id"]), True

    cols = ["image_name", "latitude", "longitude", "damage_type", "severity", "confidence",
            "timestamp", "image_path", "data_source", "area", "status", "report_count",
            "bus_id", "annotated_path", "notes", "updated_at", "last_reported"]
    rec = dict(rec)
    rec.setdefault("timestamp", now_str())
    rec.setdefault("data_source", "dataset")
    rec.setdefault("status", "Reported")
    rec.setdefault("report_count", 1)
    rec.setdefault("updated_at", rec["timestamp"])
    rec.setdefault("last_reported", rec["timestamp"])
    if not rec.get("area"):
        rec["area"] = nearest_area(rec["latitude"], rec["longitude"])
    with get_conn() as conn:
        new_id = _insert(conn, f"INSERT INTO road_events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         [rec.get(c) for c in cols])
    return get_event(new_id), False


def update_event(event_id, fields):
    allowed = {"status", "severity", "notes", "damage_type"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return get_event(event_id)
    fields["updated_at"] = now_str()
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_conn() as conn:
        conn.execute(f"UPDATE road_events SET {sets} WHERE id = ?", [*fields.values(), event_id])
    return get_event(event_id)


def delete_event(event_id):
    with get_conn() as conn:
        return conn.execute("DELETE FROM road_events WHERE id = ?", (event_id,)).rowcount > 0


def open_hazards_near(lat, lon, radius_m=VERIFY_RADIUS_M):
    """Open (not repaired) hazards within radius_m, nearest first, with `distance_m`."""
    d = radius_m / 111000.0 * 1.5
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM road_events WHERE status != 'Repaired' "
            "AND latitude BETWEEN ? AND ? AND longitude BETWEEN ? AND ?",
            (lat - d, lat + d, lon - d, lon + d)).fetchall()
    out = []
    for r in rows:
        dist = haversine_m(lat, lon, r["latitude"], r["longitude"])
        if dist <= radius_m:
            out.append({**dict(r), "distance_m": round(dist, 1)})
    return sorted(out, key=lambda e: e["distance_m"])


def mark_repaired(event_id, repair_image, method):
    """Mark a hazard repaired (only called by the AI photo verification)."""
    now = now_str()
    with get_conn() as conn:
        conn.execute("UPDATE road_events SET status = 'Repaired', repaired_at = ?, repair_image = ?, "
                     "repair_method = ?, updated_at = ? WHERE id = ?",
                     (now, repair_image, method, now, event_id))
    return get_event(event_id)


def repair_history(limit=200):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM road_events WHERE status = 'Repaired' "
                            "ORDER BY COALESCE(repaired_at, updated_at) DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def count_events():
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM road_events").fetchone()["n"]
