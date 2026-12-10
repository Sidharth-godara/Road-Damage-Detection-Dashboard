"""
auth.py - simple login for the dashboard (Flask sessions + hashed passwords in SQLite).

Two kinds of account:
  * official  - municipal officer / verifier. Logs in at /admin/login.
                Can change status, correct damage type and verify repairs.
  * citizen   - normal user. Logs in at /login (or signs up at /register).
                Can view the map, report damage (photo upload) and use phone sensor mode.

Demo accounts (admin / admin123 and citizen / citizen123) are created only when the app runs on
your own computer. Online (Hugging Face, or RDD_ONLINE=1) they are switched off and removed, and the
real official account comes from the RDD_ADMIN_USERNAME / RDD_ADMIN_PASSWORD settings, or from
scripts/create_user.py.

Every page and every /api route needs a login (see app.py). The only exception is
POST /api/detections, which bus sensors can call with the X-API-Key header (RDD_SENSOR_KEY).
Changing a record (PATCH) needs an official. Failed logins, sign-ups and uploads are rate limited.
"""
import hmac
import os
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from functools import wraps

from flask import (Blueprint, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import database as db

bp = Blueprint("auth", __name__)

ROLES = ("official", "citizen")
DEMO_USERS = [("admin", "admin123", "official", "Demo Municipal Officer"),
              ("citizen", "citizen123", "citizen", "Demo Citizen")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL,
    full_name     TEXT,
    created_at    TEXT
);
"""


def is_online():
    """True on Hugging Face Spaces or any server where RDD_ONLINE=1 is set."""
    return bool(os.environ.get("SPACE_ID") or os.environ.get("RDD_ONLINE"))


def demo_users_enabled():
    """Demo accounts: on by default locally, off online. Override with RDD_DEMO_USERS=1 or 0."""
    v = os.environ.get("RDD_DEMO_USERS")
    if v is not None:
        return v.strip() not in ("0", "false", "no", "")
    return not is_online()


def secret_key():
    """Keep the same key between restarts so logins survive (stored next to the database)."""
    if os.environ.get("RDD_SECRET_KEY"):
        return os.environ["RDD_SECRET_KEY"]
    if is_online():
        print("  WARNING: RDD_SECRET_KEY is not set. Set it as a secret on the server, otherwise "
              "logins can break on restart and the key sits on disk next to the database.", file=sys.stderr)
    path = os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), ".secret_key")
    try:
        with open(path) as f:
            key = f.read().strip()
            if key:
                return key
    except OSError:
        pass
    key = secrets.token_hex(32)
    try:
        with open(path, "w") as f:
            f.write(key)
    except OSError:
        pass
    return key


MIN_ADMIN_PASSWORD = 10


def init_users():
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
        for username, pw, role, name in DEMO_USERS:
            row = conn.execute("SELECT password_hash FROM users WHERE username=?", (username,)).fetchone()
            if demo_users_enabled():
                if not row:
                    conn.execute("INSERT INTO users (username, password_hash, role, full_name, created_at) "
                                 "VALUES (?,?,?,?,?)",
                                 (username, generate_password_hash(pw), role, name, db.now_str()))
            elif row and check_password_hash(row["password_hash"], pw):
                # demo account with its public password: remove it (a real account with this name is kept)
                conn.execute("DELETE FROM users WHERE username=?", (username,))
    _admin_from_env()


def _admin_from_env():
    """Create (or reset the password of) the official account named in RDD_ADMIN_USERNAME / RDD_ADMIN_PASSWORD."""
    username = os.environ.get("RDD_ADMIN_USERNAME", "").strip().lower()
    password = os.environ.get("RDD_ADMIN_PASSWORD", "")
    if not username or not password:
        return
    if len(password) < MIN_ADMIN_PASSWORD:
        print(f"  WARNING: RDD_ADMIN_PASSWORD must be at least {MIN_ADMIN_PASSWORD} characters; "
              "the official account was not created.", file=sys.stderr)
        return
    set_user(username, password, os.environ.get("RDD_ADMIN_NAME", "Municipal Officer"), "official")


def set_user(username, password, full_name, role):
    """Create the account, or update its password, name and role if it exists."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            conn.execute("UPDATE users SET password_hash=?, role=?, full_name=? WHERE username=?",
                         (generate_password_hash(password), role, full_name, username))
        else:
            conn.execute("INSERT INTO users (username, password_hash, role, full_name, created_at) "
                         "VALUES (?,?,?,?,?)",
                         (username, generate_password_hash(password), role, full_name, db.now_str()))


def get_user(username):
    with db.get_conn() as conn:
        r = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(r) if r else None


def create_user(username, password, full_name, role="citizen"):
    with db.get_conn() as conn:
        conn.execute("INSERT INTO users (username, password_hash, role, full_name, created_at) VALUES (?,?,?,?,?)",
                     (username, generate_password_hash(password), role, full_name, db.now_str()))


def current_user():
    if "username" not in session:
        return None
    return {"username": session["username"], "role": session.get("role"), "name": session.get("name")}


def is_official():
    return session.get("role") == "official"


def login_required(view):
    @wraps(view)
    def wrapper(*a, **kw):
        if "username" not in session:
            return redirect(url_for("auth.login", next=request.path))
        return view(*a, **kw)
    return wrapper


def sensor_key_ok():
    """True when the request carries the bus-sensor key (X-API-Key header = RDD_SENSOR_KEY)."""
    key = os.environ.get("RDD_SENSOR_KEY", "")
    given = request.headers.get("X-API-Key", "")
    return bool(key) and bool(given) and hmac.compare_digest(key.encode(), given.encode())


# ---------------- simple rate limiting (per client IP, kept in memory) ----------------
LIMITS = {                      # bucket: (max requests, per seconds)
    "login_fail": (10, 300),    # 10 wrong passwords per 5 minutes
    "register": (5, 3600),      # 5 sign-ups per hour
    "upload": (30, 600),        # 30 photo uploads / sensor reports per 10 minutes
}
_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def _client():
    return request.remote_addr or "?"


def _recent(bucket, key, now):
    _, window = LIMITS[bucket]
    q = _hits[(bucket, key)]
    while q and q[0] <= now - window:
        q.popleft()
    return q


def is_limited(bucket, key=None):
    if os.environ.get("RDD_RATE_LIMIT", "1") == "0":
        return False
    with _hits_lock:
        return len(_recent(bucket, key or _client(), time.time())) >= LIMITS[bucket][0]


def hit(bucket, key=None):
    with _hits_lock:
        now = time.time()
        _recent(bucket, key or _client(), now).append(now)


def reset_limits():
    with _hits_lock:
        _hits.clear()


def official_required(view):
    """For API routes that change records."""
    @wraps(view)
    def wrapper(*a, **kw):
        if not is_official():
            return jsonify({"error": "only a municipal official can do this - log in at /admin/login"}), 403
        return view(*a, **kw)
    return wrapper


def _safe_next(default="/"):
    nxt = request.values.get("next", "")
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


def _do_login(role, template):
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        if is_limited("login_fail"):
            return render_template(template, role=role, error="Too many wrong attempts. Try again in a few minutes.",
                                   next=request.values.get("next", "")), 429
        user = get_user(username)
        if not user or not check_password_hash(user["password_hash"], password):
            hit("login_fail")
            error = "Wrong username or password."
        elif user["role"] != role:
            error = ("This is an official account. Use the Official login." if user["role"] == "official"
                     else "This is a citizen account. Use the Citizen login.")
        else:
            session.clear()
            session.permanent = True
            session.update(username=user["username"], role=user["role"], name=user["full_name"] or user["username"])
            return redirect(_safe_next())
    return render_template(template, role=role, error=error, next=request.values.get("next", ""))


@bp.route("/login", methods=["GET", "POST"])
def login():
    return _do_login("citizen", "login.html")


@bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    return _do_login("official", "login.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        full_name = request.form.get("full_name", "").strip()[:60]
        if is_limited("register"):
            return render_template("login.html", role="register",
                                   error="Too many sign-ups from this network. Try again later.", next=""), 429
        if not (3 <= len(username) <= 30) or not username.replace("_", "").replace(".", "").isalnum():
            error = "Username: 3-30 letters/numbers."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        elif get_user(username):
            error = "That username is taken."
        else:
            create_user(username, password, full_name or username)  # always citizen
            hit("register")
            session.clear()
            session.permanent = True
            session.update(username=username, role="citizen", name=full_name or username)
            return redirect("/")
    return render_template("login.html", role="register", error=error, next="")


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/api/me")
def me():
    return jsonify({"user": current_user()})
