"""
auth.py - simple login for the dashboard (Flask sessions + hashed passwords in SQLite).

Two kinds of account:
  * official  - municipal officer / verifier. Logs in at /admin/login.
                Can change status, correct damage type and verify repairs.
  * citizen   - normal user. Logs in at /login (or signs up at /register).
                Can view the map, report damage (photo upload) and use phone sensor mode.

Demo accounts created automatically:
  official:  admin   / admin123
  citizen:   citizen / citizen123

Only the web pages need a login. The sensor API (POST /api/detections) stays open so the
bus simulator and phones can send data. Changing a record (PATCH) needs an official.
"""
import os
import secrets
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


def secret_key():
    """Keep the same key between restarts so logins survive (stored next to the database)."""
    if os.environ.get("RDD_SECRET_KEY"):
        return os.environ["RDD_SECRET_KEY"]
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


def init_users():
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
        for username, pw, role, name in DEMO_USERS:
            if not conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                conn.execute("INSERT INTO users (username, password_hash, role, full_name, created_at) "
                             "VALUES (?,?,?,?,?)",
                             (username, generate_password_hash(pw), role, name, db.now_str()))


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
        user = get_user(username)
        if not user or not check_password_hash(user["password_hash"], password):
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
        if not (3 <= len(username) <= 30) or not username.replace("_", "").replace(".", "").isalnum():
            error = "Username: 3-30 letters/numbers."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        elif get_user(username):
            error = "That username is taken."
        else:
            create_user(username, password, full_name or username)  # always citizen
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
