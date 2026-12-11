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
import hashlib
import hmac
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from functools import wraps

from flask import (Blueprint, g, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import database as db
import mailer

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


# Columns added later (password reset by e-mail); added automatically to an older database.
USER_COLUMNS = {"email": "TEXT", "reset_hash": "TEXT", "reset_expires": "TEXT", "google_sub": "TEXT"}
RESET_MINUTES = 30


def _migrate_users(conn):
    if db.IS_PG:
        for col, typ in USER_COLUMNS.items():
            conn.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col} {typ}")
    else:
        have = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        for col, typ in USER_COLUMNS.items():
            if col not in have:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")


def init_users():
    with db.get_conn() as conn:
        conn.executescript(SCHEMA)
        _migrate_users(conn)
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


def create_user(username, password, full_name, role="citizen", email=None):
    with db.get_conn() as conn:
        conn.execute("INSERT INTO users (username, password_hash, role, full_name, created_at, email) "
                     "VALUES (?,?,?,?,?,?)",
                     (username, generate_password_hash(password), role, full_name, db.now_str(), email or None))


def valid_email(e):
    return bool(re.fullmatch(r"[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}", e or "")) and len(e) <= 120


def set_email(username, email):
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET email = ? WHERE username = ?", (email or None, username))


def set_password(username, password):
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET password_hash = ?, reset_hash = NULL, reset_expires = NULL WHERE username = ?",
                     (generate_password_hash(password), username))


def current_user():
    """The logged-in user, checked against the database once per request, so a removed account
    or a changed role takes effect immediately (not only after the login cookie expires)."""
    if "username" not in session:
        return None
    if "rdd_user" not in g:
        row = get_user(session["username"])
        if not row:
            session.clear()
            g.rdd_user = None
        else:
            session["role"] = row["role"]
            g.rdd_user = {"username": row["username"], "role": row["role"],
                          "name": row["full_name"] or row["username"]}
    return g.rdd_user


def is_official():
    u = current_user()
    return bool(u) and u["role"] == "official"


def super_admin_username():
    """The main official, who alone can manage accounts: RDD_ADMIN_USERNAME from the server settings
    (on your own computer without that setting, the demo account 'admin')."""
    name = os.environ.get("RDD_ADMIN_USERNAME", "").strip().lower()
    if name:
        return name
    return "admin" if demo_users_enabled() else ""


def is_super_admin():
    u = current_user()
    return bool(u) and u["role"] == "official" and u["username"] == super_admin_username()


def login_required(view):
    @wraps(view)
    def wrapper(*a, **kw):
        if current_user() is None:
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
    "forgot": (5, 3600),        # 5 password-reset e-mails per hour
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
        email = request.form.get("email", "").strip().lower()
        if is_limited("register"):
            return render_template("login.html", role="register",
                                   error="Too many sign-ups from this network. Try again later.", next=""), 429
        if not (3 <= len(username) <= 30) or not username.replace("_", "").replace(".", "").isalnum():
            error = "Username: 3-30 letters/numbers."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        elif not request.form.get("agree"):
            error = "Please accept the privacy policy and terms to create an account."
        elif email and not valid_email(email):
            error = "That e-mail address doesn't look right."
        elif get_user(username):
            error = "That username is taken."
        else:
            create_user(username, password, full_name or username, role="citizen", email=email)  # citizens only
            hit("register")
            session.clear()
            session.permanent = True
            session.update(username=username, role="citizen", name=full_name or username)
            return redirect("/")
    return render_template("login.html", role="register", error=error, next="")


# ---------------- Sign in with Google (citizens only) ----------------
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


def google_enabled():
    """The Google button shows only when GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set."""
    return bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))


def _http_json(url, data=None, headers=None):
    import json
    import urllib.parse
    import urllib.request
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def google_redirect_uri():
    """The address Google sends people back to. It must match "Authorized redirect URIs" in Google Cloud exactly.
    GOOGLE_REDIRECT_URI wins; on Render, RENDER_EXTERNAL_URL (set by Render) gives the public https address."""
    if os.environ.get("GOOGLE_REDIRECT_URI"):
        return os.environ["GOOGLE_REDIRECT_URI"].strip()
    base = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if base:
        return base + "/auth/google/callback"
    uri = url_for("auth.google_callback", _external=True)
    if is_online() and uri.startswith("http://"):
        uri = "https://" + uri[len("http://"):]  # public sites are always https
    return uri


def google_exchange(code, redirect_uri, verifier):
    """Swap the one-time code for the user's Google profile (sub, email, email_verified, name)."""
    tok = _http_json(GOOGLE_TOKEN_URL, data={
        "code": code, "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"], "redirect_uri": redirect_uri,
        "grant_type": "authorization_code", "code_verifier": verifier})
    return _http_json(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {tok['access_token']}"})


def _unique_username(email):
    base = re.sub(r"[^a-z0-9_.]", "", email.split("@")[0].lower())[:24] or "citizen"
    if len(base) < 3:
        base = (base + "user")[:24]
    name, n = base, 1
    while get_user(name):
        n += 1
        name = f"{base}{n}"
    return name


def google_user(info):
    """Find or create the citizen account for a Google profile. Returns (user row, error)."""
    sub = str(info.get("sub", ""))
    email = (info.get("email") or "").strip().lower()
    if not sub or not email or not info.get("email_verified"):
        return None, "Your Google account has no verified e-mail address."
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE google_sub = ?", (sub,)).fetchone()
        if not row:
            row = conn.execute("SELECT * FROM users WHERE LOWER(email) = ? ORDER BY id", (email,)).fetchone()
    user = dict(row) if row else None
    if user and user["role"] != "citizen":
        # official accounts never log in through Google: they use their password at /admin/login
        return None, "This e-mail belongs to an official account. Officials log in with their password."
    if user:
        with db.get_conn() as conn:
            conn.execute("UPDATE users SET google_sub = ?, email = COALESCE(email, ?) WHERE username = ?",
                         (sub, email, user["username"]))
        return get_user(user["username"]), None
    username = _unique_username(email)
    create_user(username, secrets.token_urlsafe(32), (info.get("name") or username)[:60], role="citizen", email=email)
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET google_sub = ? WHERE username = ?", (sub, username))
    return get_user(username), None


@bp.route("/auth/google")
def google_start():
    if not google_enabled():
        return redirect(url_for("auth.login"))
    import base64
    import urllib.parse
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    session["g_state"], session["g_verifier"] = state, verifier
    session["g_next"] = _safe_next()
    params = {"client_id": os.environ["GOOGLE_CLIENT_ID"], "response_type": "code", "scope": "openid email profile",
              "redirect_uri": google_redirect_uri(), "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"}
    return redirect(GOOGLE_AUTH_URL + "?" + urllib.parse.urlencode(params))


@bp.route("/auth/google/callback")
def google_callback():
    state, verifier = session.pop("g_state", None), session.pop("g_verifier", None)
    nxt = session.pop("g_next", "/")
    def fail(msg):
        return render_template("login.html", role="citizen", error=msg, next=nxt), 400
    if not google_enabled():
        return redirect(url_for("auth.login"))
    if request.args.get("error"):
        return fail("Google sign-in was cancelled.")
    if not state or not hmac.compare_digest(state, request.args.get("state", "")):
        return fail("Google sign-in expired. Please try again.")
    try:
        info = google_exchange(request.args.get("code", ""), google_redirect_uri(), verifier)
    except Exception:
        return fail("Could not reach Google. Please try again.")
    user, error = google_user(info)
    if error:
        return fail(error)
    session.clear()
    session.permanent = True
    session.update(username=user["username"], role="citizen", name=user["full_name"] or user["username"])
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")


# ---------------- Forgot password (citizens, by e-mail) ----------------
def _hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _find_citizen(who):
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE role = 'citizen' AND (username = ? OR LOWER(email) = ?)",
                           (who, who)).fetchone()
    return dict(row) if row else None


@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    sent = False
    error = None
    if request.method == "POST":
        who = request.form.get("who", "").strip().lower()
        if is_limited("forgot"):
            error = "Too many requests. Try again in an hour."
        elif not who:
            error = "Enter your username or e-mail."
        else:
            hit("forgot")
            user = _find_citizen(who)
            # The page shows the same answer either way (so nobody can test which e-mails have accounts),
            # but the server log (Render -> Logs) says what happened, to help the administrator.
            if not user:
                other = None
                with db.get_conn() as conn:
                    other = conn.execute("SELECT role FROM users WHERE username = ? OR LOWER(email) = ?",
                                         (who, who)).fetchone()
                print(f"[forgot] '{who}': " + ("belongs to an official account - officials don't get reset e-mails"
                                               if other else "no citizen account has this username or e-mail"))
            elif not user.get("email"):
                print(f"[forgot] '{who}': account '{user['username']}' has no e-mail saved")
            elif not mailer.enabled():
                print("[forgot] e-mail is not set up (BREVO_API_KEY / RDD_MAIL_FROM missing)")
            else:
                token = secrets.token_urlsafe(32)
                expires = (datetime.now() + timedelta(minutes=RESET_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
                with db.get_conn() as conn:
                    conn.execute("UPDATE users SET reset_hash = ?, reset_expires = ? WHERE username = ?",
                                 (_hash_token(token), expires, user["username"]))
                base = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
                link = base + url_for("auth.reset", token=token) if base else url_for("auth.reset", token=token,
                                                                                      _external=True)
                ok = mailer.send(user["email"], "Reset your password - Road Damage Dashboard",
                                 f"Hello {user['full_name'] or user['username']},\n\n"
                                 f"Open this link to choose a new password for '{user['username']}':\n{link}\n\n"
                                 f"The link works once and expires in {RESET_MINUTES} minutes. "
                                 "If you didn't ask for this, ignore this e-mail.")
                print(f"[forgot] reset e-mail for '{user['username']}': " + ("sent" if ok else f"FAILED - {mailer.last_error}"))
            sent = True  # same answer whether or not the account exists
    return render_template("forgot.html", mode="forgot", sent=sent, error=error, mail_on=mailer.enabled())


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE reset_hash = ?", (_hash_token(token),)).fetchone()
    user = dict(row) if row else None
    if not user or not user.get("reset_expires") or user["reset_expires"] < db.now_str():
        return render_template("forgot.html", mode="expired", sent=False, error=None, mail_on=mailer.enabled()), 400
    error = None
    if request.method == "POST":
        pw = request.form.get("password", "")
        if len(pw) < 8:
            error = "Password must be at least 8 characters."
        elif pw != request.form.get("password2", ""):
            error = "The two passwords don't match."
        else:
            set_password(user["username"], pw)  # also cancels the link
            return render_template("forgot.html", mode="done", sent=False, error=None, mail_on=True)
    return render_template("forgot.html", mode="reset", username=user["username"], error=error, sent=False,
                           mail_on=True)


@bp.route("/account", methods=["GET", "POST"])
def account():
    """Logged-in users add their e-mail (for password reset) or change their password."""
    u = current_user()
    if u is None:
        return redirect(url_for("auth.login", next=request.path))
    row = get_user(u["username"])
    notice = error = None
    if request.method == "POST":
        if not _csrf_ok():
            error = "The form expired. Please try again."
        elif request.form.get("action") == "email":
            email = request.form.get("email", "").strip().lower()
            if email and not valid_email(email):
                error = "That e-mail address doesn't look right."
            else:
                set_email(u["username"], email)
                notice = "E-mail saved." if email else "E-mail removed."
        elif request.form.get("action") == "password":
            if not check_password_hash(row["password_hash"], request.form.get("current", "")):
                error = "Your current password is wrong."
            elif len(request.form.get("password", "")) < (MIN_ADMIN_PASSWORD if u["role"] == "official" else 8):
                error = "The new password is too short."
            else:
                set_password(u["username"], request.form["password"])
                notice = "Password changed."
        row = get_user(u["username"])
    return render_template("account.html", me=u, email=row.get("email") or "", csrf=_csrf_token(),
                           notice=notice, error=error, mail_on=mailer.enabled(),
                           min_len=MIN_ADMIN_PASSWORD if u["role"] == "official" else 8)


# ---------------- Manage officials (officials only) ----------------
def list_users():
    with db.get_conn() as conn:
        rows = conn.execute("SELECT username, full_name, role, created_at, email FROM users "
                            "ORDER BY CASE WHEN role = 'official' THEN 0 ELSE 1 END, username").fetchall()
    return [dict(r) for r in rows]


def delete_user(username):
    with db.get_conn() as conn:
        conn.execute("DELETE FROM users WHERE username = ?", (username,))


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def _csrf_ok():
    sent = request.form.get("csrf", "")
    return bool(sent) and hmac.compare_digest(sent, session.get("csrf", ""))


def _valid_username(u):
    return 3 <= len(u) <= 30 and u.replace("_", "").replace(".", "").isalnum()


def _users_page(error=None, notice=None, status=200):
    return render_template("admin_users.html", users=list_users(), me=current_user(), error=error, notice=notice,
                           csrf=_csrf_token(), env_admin=os.environ.get("RDD_ADMIN_USERNAME", "").strip().lower(),
                           min_len=MIN_ADMIN_PASSWORD, google_redirect=google_redirect_uri(),
                           mail_on=mailer.enabled(), mail_from=os.environ.get("RDD_MAIL_FROM", "")), status


@bp.route("/admin/users", methods=["GET", "POST"])
def manage_users():
    """The main administrator (RDD_ADMIN_USERNAME) adds officials, resets passwords and removes accounts."""
    if current_user() is None:
        return redirect(url_for("auth.admin_login", next=request.path))
    if not is_super_admin():
        return render_template("login.html", role="official", next=request.path,
                               error="Only the main administrator can manage accounts."), 403
    if request.method == "GET":
        return _users_page()
    if not _csrf_ok():
        return _users_page(error="The form expired. Please try again.", status=400)

    action = request.form.get("action")
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    me = session["username"]
    if action == "testmail":
        to = request.form.get("email", "").strip().lower()
        if not mailer.enabled():
            return _users_page(error="E-mail is not set up: add BREVO_API_KEY and RDD_MAIL_FROM in Render → Environment.",
                               status=400)
        if not valid_email(to):
            return _users_page(error="Enter a valid e-mail address for the test.", status=400)
        ok = mailer.send(to, "Test e-mail - Road Damage Dashboard",
                         "This is a test from your Road Damage Dashboard. Password reset e-mails will work.")
        if ok:
            return _users_page(notice=f"Test e-mail sent to {to}. Check the inbox (and the spam folder).")
        return _users_page(error=f"The test e-mail failed: {mailer.last_error}", status=502)

    if action == "add":
        full_name = request.form.get("full_name", "").strip()[:60]
        role = request.form.get("role", "official")
        if role not in ROLES:
            return _users_page(error="Unknown role.", status=400)
        if not _valid_username(username):
            return _users_page(error="Username: 3-30 letters or numbers (. and _ allowed).", status=400)
        if get_user(username):
            return _users_page(error=f"The username '{username}' is already taken.", status=400)
        if len(password) < MIN_ADMIN_PASSWORD:
            return _users_page(error=f"Password must be at least {MIN_ADMIN_PASSWORD} characters.", status=400)
        set_user(username, password, full_name or username, role)
        return _users_page(notice=f"Created {role} account '{username}'. Give them the password privately.")

    user = get_user(username)
    if not user:
        return _users_page(error="That account does not exist.", status=404)
    if action == "reset":
        if len(password) < MIN_ADMIN_PASSWORD:
            return _users_page(error=f"New password must be at least {MIN_ADMIN_PASSWORD} characters.", status=400)
        set_user(username, password, user["full_name"] or username, user["role"])
        return _users_page(notice=f"Password changed for '{username}'.")
    if action == "delete":
        if username == me:
            return _users_page(error="You can't remove your own account while logged in.", status=400)
        officials = [u for u in list_users() if u["role"] == "official"]
        if user["role"] == "official" and len(officials) <= 1:
            return _users_page(error="You can't remove the last official.", status=400)
        delete_user(username)
        return _users_page(notice=f"Removed '{username}'.")
    return _users_page(error="Unknown action.", status=400)


@bp.route("/privacy")
@bp.route("/terms")
def legal():
    """Privacy policy and terms of use (public page)."""
    contact = (os.environ.get("RDD_CONTACT_EMAIL") or os.environ.get("RDD_MAIL_FROM") or "").strip()
    return render_template("legal.html", contact=contact)


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/api/me")
def me():
    return jsonify({"user": current_user()})
