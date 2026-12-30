"""Drawing Transmittal App

Engineers prepare a drawing transmittal (drawings + email to an external party).
The regional lead reviews it and, on approval, the email goes out from the
lead's own email ID through the company mail server. Every step is logged.

Run `python app.py init` once to create the database and the admin user.
Run `python run_server.py` to start the server for the office network.
"""
import csv
import functools
import hashlib
import io
import os
import re
import secrets
import smtplib
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for, Response)
from werkzeug.security import check_password_hash, generate_password_hash

import mailer
import nas

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TRANSMITTAL_DATA_DIR", os.path.join(BASE_DIR, "data"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
DB_PATH = os.path.join(DATA_DIR, "transmittal.db")

DEFAULT_SETTINGS = {
    "company_name": "ENTRACO BKS Bus Ducts Pvt. Ltd.",
    "app_credit": "Prepared by Venugopalan, Head of Design",
    "logo_file": "",                # set by logo upload in Settings
    "logo_in_email": "1",
    "regions": "Kerala,West Bengal,Nashik",
    "purposes": "For Approval,For Information,For Construction,For Fabrication,As Built,For Comments",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_security": "starttls",      # starttls | ssl | none
    "smtp_auth": "1",
    "smtp_verify_cert": "1",
    "smtp_login_format": "email",     # email | localpart
    "imap_host": "",
    "imap_port": "993",
    "imap_sent_folder": "Sent",
    "cc_engineer": "1",
    "bcc_sender": "0",              # Gmail saves to Sent folder by itself
    "always_cc": "",
    "mail_footer": "This email and its attachments are confidential and intended only for the addressee.",
    "allowed_ext": "pdf,dwg,dxf,dwf,zip,xlsx,xls,docx,doc,jpg,jpeg,png",
    "max_total_mb": "18",           # Google limit is 25 MB after encoding (+33%)
    "max_files": "20",
    "max_recipients": "100",        # Google SMTP limit per message
    # Large files: upload to Synology NAS and send a download link instead of attachments
    "nas_enabled": "0",
    "nas_url": "",                  # address the app uses to reach the NAS, e.g. https://192.168.1.10:5001
    "nas_user": "",
    "nas_password_enc": "",         # encrypted; edited separately, never shown
    "nas_folder": "/Transmittals",
    "nas_link_days": "30",
    "nas_link_password": "",
    "nas_verify_cert": "1",
    "nas_max_mb": "500",
    # Design output door (internal releases)
    "departments": "Production,Purchase,Projects/Sales,QC,Stores,Site",
    "internal_max_mb": "500",
    "app_url": "",                  # e.g. http://192.168.220.35:8080, used for links in notification mails
    "notify_email": "",             # mailbox that sends internal notification mails (e.g. design@...)
    "notify_password_enc": "",
}
SECRET_SETTINGS = ("nas_password_enc", "logo_file", "notify_password_enc")   # not saved from the settings text form
LOGO_EXT = ("png", "jpg", "jpeg")

EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


# ----------------------------------------------------------------------------
# Secrets: Flask session key and the key used to encrypt stored mail passwords
# ----------------------------------------------------------------------------
def _load_or_create_secret(name, generator):
    path = os.path.join(DATA_DIR, name)
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read().strip()
    os.makedirs(DATA_DIR, exist_ok=True)
    value = generator()
    with open(path, "wb") as f:
        f.write(value)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def create_app():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=_load_or_create_secret("flask_secret.key", lambda: secrets.token_hex(32).encode()),
        MAX_CONTENT_LENGTH=1024 * 1024 * 1024,     # hard upper limit 1 GB; real limits are in settings
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
    )
    app.fernet = Fernet(_load_or_create_secret("mail_password.key", Fernet.generate_key))
    return app


app = create_app()


# ----------------------------------------------------------------------------
# Database helpers
# ----------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=30)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    with open(os.path.join(BASE_DIR, "schema.sql")) as f:
        db.executescript(f.read())
    for k, v in DEFAULT_SETTINGS.items():
        db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    migrate_users_table(db)
    if "release_id" not in {r[1] for r in db.execute("PRAGMA table_info(audit)")}:
        db.execute("ALTER TABLE audit ADD COLUMN release_id INTEGER")
    cols = {r[1] for r in db.execute("PRAGMA table_info(requests)")}
    for col, decl in (("delivery", "TEXT NOT NULL DEFAULT 'attach'"), ("share_url", "TEXT"),
                      ("share_expires", "TEXT")):
        if col not in cols:
            db.execute(f"ALTER TABLE requests ADD COLUMN {col} {decl}")
    db.commit()
    db.close()


def migrate_users_table(db):
    """Older installs: allow role 'dept' and add department / release permission columns."""
    sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    if "'dept'" in sql:
        return
    cols = [r[1] for r in db.execute("PRAGMA table_info(users)")]
    db.commit()
    db.execute("PRAGMA foreign_keys = OFF")
    db.execute("""CREATE TABLE users_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL,
        email TEXT NOT NULL, password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('engineer', 'lead', 'admin', 'dept')),
        region TEXT, designation TEXT, department TEXT, release_perms TEXT, smtp_password_enc TEXT,
        active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
    keep = ", ".join(c for c in cols if c not in ("department", "release_perms"))
    db.execute(f"INSERT INTO users_new ({keep}) SELECT {keep} FROM users")
    db.execute("DROP TABLE users")
    db.execute("ALTER TABLE users_new RENAME TO users")
    db.commit()
    db.execute("PRAGMA foreign_keys = ON")


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_settings():
    rows = get_db().execute("SELECT key, value FROM settings").fetchall()
    s = dict(DEFAULT_SETTINGS)
    s.update({r["key"]: r["value"] or "" for r in rows})
    return s


def regions_list(settings=None):
    s = settings or get_settings()
    return [r.strip() for r in s["regions"].split(",") if r.strip()]


def departments_list(settings=None):
    s = settings or get_settings()
    return [d.strip() for d in s["departments"].split(",") if d.strip()]


def region_code(region):
    words = re.findall(r"[A-Za-z0-9]+", region)
    if len(words) > 1:
        return "".join(w[0] for w in words).upper()
    return (words[0][:3] if words else "GEN").upper()


def audit(action, request_id=None, details=None, user_id=None):
    db = get_db()
    uid = user_id if user_id is not None else (g.user["id"] if g.get("user") else None)
    db.execute("INSERT INTO audit(ts, user_id, request_id, action, details) VALUES (?,?,?,?,?)",
               (now(), uid, request_id, action, details))
    db.commit()


def encrypt(text):
    return app.fernet.encrypt(text.encode()).decode()


def decrypt(token):
    try:
        return app.fernet.decrypt(token.encode()).decode()
    except (InvalidToken, AttributeError):
        return None


init_db()   # safe to run every start: creates missing tables and default settings only


# ----------------------------------------------------------------------------
# Login, roles, CSRF
# ----------------------------------------------------------------------------
_failed_logins = {}   # username -> (count, first_fail_time)


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = get_db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if g.user is None:
            session.clear()
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not token or token != session.get("csrf_token"):
            abort(400, "Form expired. Go back, refresh the page and try again.")
    # Fresh install with no admin yet (e.g. on the NAS): send everyone to the one-time setup page
    if request.endpoint not in ("first_setup", "static", "logo") and not admin_exists():
        return redirect(url_for("first_setup"))


def admin_exists():
    return get_db().execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone() is not None


@app.route("/setup", methods=["GET", "POST"])
def first_setup():
    """Create the first admin from the browser. Works only while no admin exists."""
    if admin_exists():
        return redirect(url_for("login"))
    f = request.form
    if request.method == "POST":
        username = f.get("username", "").strip().lower()
        full_name, email, pw = f.get("full_name", "").strip(), f.get("email", "").strip(), f.get("password", "")
        errors = []
        if not re.match(r"^[a-z0-9._-]{3,30}$", username):
            errors.append("Username: 3 to 30 characters, letters, numbers, dot, dash or underscore.")
        if not full_name:
            errors.append("Full name is required.")
        if not EMAIL_RE.match(email):
            errors.append("Valid email is required.")
        if len(pw) < 8 or pw != f.get("again", ""):
            errors.append("Password must be at least 8 characters and both entries must match.")
        if not errors:
            db = get_db()
            db.execute("""INSERT INTO users(username, full_name, email, password_hash, role, region, active, created_at)
                          VALUES (?,?,?,?, 'admin', NULL, 1, ?)""",
                       (username, full_name, email, generate_password_hash(pw), now()))
            db.commit()
            audit("first admin created", details=username, user_id=None)
            flash("Admin created. Log in now.", "ok")
            return redirect(url_for("login"))
        for e in errors:
            flash(e, "error")
    return render_template("setup.html", form=f)


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.context_processor
def inject_globals():
    pending = 0
    if g.get("user") and g.user["role"] == "lead":
        pending = get_db().execute(
            "SELECT COUNT(*) FROM requests WHERE region=? AND status IN ('pending','failed')",
            (g.user["region"],)).fetchone()[0]
    s = get_settings()
    return {"me": g.get("user"), "pending_count": pending, "company_name": s["company_name"],
            "app_credit": s["app_credit"], "has_logo": logo_path(s) is not None, "logo_ver": s["logo_file"]}


def login_required(*roles):
    def deco(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            if roles and g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return deco


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        count, first = _failed_logins.get(username, (0, 0))
        if count >= 5 and time.time() - first < 300:
            flash("Too many wrong attempts. Try again after 5 minutes.", "error")
            return render_template("login.html")
        user = get_db().execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            _failed_logins.pop(username, None)
            session.clear()
            session.permanent = True
            session["uid"] = user["id"]
            audit("login", user_id=user["id"])
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
        if count == 0 or time.time() - first >= 300:
            _failed_logins[username] = (1, time.time())
        else:
            _failed_logins[username] = (count + 1, first)
        flash("Wrong username or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/change-password", methods=["GET", "POST"])
@login_required()
def change_password():
    if request.method == "POST":
        old, new, again = (request.form.get(k, "") for k in ("old", "new", "again"))
        if not check_password_hash(g.user["password_hash"], old):
            flash("Current password is wrong.", "error")
        elif len(new) < 8:
            flash("New password must be at least 8 characters.", "error")
        elif new != again:
            flash("New passwords do not match.", "error")
        else:
            db = get_db()
            db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), g.user["id"]))
            db.commit()
            audit("password changed")
            flash("Password changed.", "ok")
            return redirect(url_for("dashboard"))
    return render_template("change_password.html")


# ----------------------------------------------------------------------------
# Request access rules
# ----------------------------------------------------------------------------
def load_request(req_id):
    req = get_db().execute(
        """SELECT r.*, u.full_name AS engineer_name, u.email AS engineer_email,
                  l.full_name AS lead_name
           FROM requests r JOIN users u ON u.id = r.created_by
           LEFT JOIN users l ON l.id = r.lead_id WHERE r.id=?""", (req_id,)).fetchone()
    if req is None:
        abort(404)
    if not can_view(req):
        abort(403)
    return req


def can_view(req):
    u = g.user
    return (u["role"] == "admin" or req["created_by"] == u["id"]
            or (u["role"] == "lead" and req["region"] == u["region"]))


def can_approve(req):
    u = g.user
    return u["role"] == "lead" and req["region"] == u["region"] and req["status"] in ("pending", "failed")


def visible_requests_sql():
    """WHERE clause + params limiting the register to what the user may see."""
    u = g.user
    if u["role"] == "admin":
        return "1=1", []
    if u["role"] == "lead":
        return "(r.region=? OR r.created_by=?)", [u["region"], u["id"]]
    return "r.created_by=?", [u["id"]]


# ----------------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------------
@app.route("/")
@login_required()
def dashboard():
    if g.user["role"] == "dept":
        return redirect(url_for("dept_inbox"))
    db = get_db()
    where, params = visible_requests_sql()
    base = f"""SELECT r.*, u.full_name AS engineer_name,
                 (SELECT COUNT(*) FROM drawings d WHERE d.request_id=r.id) AS n_drawings
               FROM requests r JOIN users u ON u.id=r.created_by WHERE {where}"""
    to_approve = []
    if g.user["role"] == "lead":
        to_approve = db.execute(base + " AND r.region=? AND r.status IN ('pending','failed') ORDER BY r.id",
                                params + [g.user["region"]]).fetchall()
    recent = db.execute(base + " ORDER BY r.id DESC LIMIT 25", params).fetchall()
    return render_template("dashboard.html", to_approve=to_approve, recent=recent)


# ----------------------------------------------------------------------------
# New transmittal request (engineer)
# ----------------------------------------------------------------------------
def _validate_emails(text, field, required):
    emails = mailer.split_emails(text)
    if required and not emails:
        return [f"{field}: enter at least one email address."], emails
    bad = [e for e in emails if not EMAIL_RE.match(e)]
    return ([f"{field}: invalid email address: {', '.join(bad)}"] if bad else []), emails


@app.route("/request/new", methods=["GET", "POST"])
@login_required("engineer", "lead")
def new_request():
    s = get_settings()
    allowed = [x.strip().lower().lstrip(".") for x in s["allowed_ext"].split(",") if x.strip()]
    max_total = float(s["max_total_mb"] or 18) * 1024 * 1024
    max_files = int(s["max_files"] or 20)
    db = get_db()

    if request.method == "POST":
        f = request.form
        errors = []
        project, party, purpose = f.get("project", "").strip(), f.get("party_name", "").strip(), f.get("purpose", "").strip()
        subject, message = f.get("subject", "").strip(), f.get("message", "").strip()
        for val, name in ((project, "Project"), (party, "External party name"), (purpose, "Purpose"),
                          (subject, "Subject"), (message, "Message")):
            if not val:
                errors.append(f"{name} is required.")
        e1, to_list = _validate_emails(f.get("to_emails", ""), "To", True)
        e2, cc_list = _validate_emails(f.get("cc_emails", ""), "CC", False)
        errors += e1 + e2
        auto_added = {g.user["email"].lower()} | {e.lower() for e in mailer.split_emails(s["always_cc"])}
        total_rcpt = len({e.lower() for e in to_list + cc_list} | auto_added) + 1   # +1: the lead
        if total_rcpt > int(s.get("max_recipients") or 100):
            errors.append(f"Too many recipients ({total_rcpt} including automatic CC). The mail server allows "
                          f"{s.get('max_recipients') or 100} per mail. Split into two transmittals.")

        drawings = []
        for no, rev, title in zip(f.getlist("dwg_no"), f.getlist("dwg_rev"), f.getlist("dwg_title")):
            no, rev, title = no.strip(), rev.strip(), title.strip()
            if not (no or rev or title):
                continue
            if not no or not rev:
                errors.append(f"Drawing row '{no or title}': drawing number and revision are both required.")
            drawings.append((no, rev, title))
        if not drawings:
            errors.append("Enter at least one drawing in the drawing list.")

        files = [fl for fl in request.files.getlist("files") if fl and fl.filename]
        if not files:
            errors.append("Attach at least one file.")
        if len(files) > max_files:
            errors.append(f"Maximum {max_files} files allowed in one transmittal.")
        file_data, total = [], 0     # (orig_name, stored_name, size, sha256)
        for fl in files:
            name = os.path.basename(fl.filename.replace("\\", "/"))
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in allowed:
                errors.append(f"File type '.{ext}' is not allowed ({name}). Allowed: {', '.join(allowed)}")
                continue
            stored = uuid.uuid4().hex + ".bin"
            h, size = hashlib.sha256(), 0
            with open(os.path.join(UPLOAD_DIR, stored), "wb") as out:      # save in chunks, not in memory
                for chunk in iter(lambda: fl.stream.read(1024 * 1024), b""):
                    h.update(chunk); size += len(chunk); out.write(chunk)
            total += size
            file_data.append((name, stored, size, h.hexdigest()))
        delivery = "attach"
        nas_on = s["nas_enabled"] == "1"
        if total > max_total:
            nas_max = float(s["nas_max_mb"] or 500) * 1024 * 1024
            if nas_on and total <= nas_max:
                delivery = "link"
            elif nas_on:
                errors.append(f"Total size is {total/1048576:.1f} MB. Even the NAS link limit is "
                              f"{s['nas_max_mb']} MB. Split into two transmittals.")
            else:
                errors.append(f"Total attachment size is {total/1048576:.1f} MB. Limit is {s['max_total_mb']} MB. "
                              "Split into two transmittals or compress the files.")

        region = g.user["region"]
        if not region:
            errors.append("Your user account has no region. Ask the admin to set your region.")

        if errors:
            for _n, stored, _sz, _h in file_data:      # discard the uploaded files
                try:
                    os.remove(os.path.join(UPLOAD_DIR, stored))
                except OSError:
                    pass
            for e in errors:
                flash(e, "error")
            return render_template("new_request.html", form=f, drawings=drawings or [("", "", "")],
                                   settings=s, allowed=allowed)

        # Transmittal number: TR-<REGION>-<YEAR>-<SEQ>, sequence per region per year
        year = datetime.now().year
        prefix = f"TR-{region_code(region)}-{year}-"
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT tr_no FROM requests WHERE tr_no LIKE ? ORDER BY id DESC LIMIT 1",
                          (prefix + "%",)).fetchone()
        seq = int(last["tr_no"].rsplit("-", 1)[1]) + 1 if last else 1
        tr_no = f"{prefix}{seq:04d}"
        cur = db.execute(
            """INSERT INTO requests(tr_no, region, created_by, project, party_name, purpose, to_emails, cc_emails,
                                    subject, message, status, created_at, delivery)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?)""",
            (tr_no, region, g.user["id"], project, party, purpose, ", ".join(to_list), ", ".join(cc_list),
             subject, message, now(), delivery))
        rid = cur.lastrowid
        for no, rev, title in drawings:
            db.execute("INSERT INTO drawings(request_id, drawing_no, revision, title) VALUES (?,?,?,?)",
                       (rid, no, rev, title))
        for name, stored, size, sha in file_data:
            db.execute("INSERT INTO attachments(request_id, orig_name, stored_name, size, sha256) VALUES (?,?,?,?,?)",
                       (rid, name, stored, size, sha))
        db.commit()
        audit("submitted", rid, f"{len(drawings)} drawings, {len(file_data)} files ({total/1048576:.1f} MB, "
                                f"{'NAS download link' if delivery == 'link' else 'email attachment'}), "
                                f"to {', '.join(to_list)}")
        flash(f"Transmittal {tr_no} submitted to the {region} lead for approval."
              + (f" Files are {total/1048576:.1f} MB, so they will be sent as a NAS download link."
                 if delivery == "link" else ""), "ok")
        return redirect(url_for("view_request", req_id=rid))

    # GET: optionally copy details from an earlier request (e.g. after rejection)
    form, drawings = {}, [("", "", "")]
    src_id = request.args.get("copy", type=int)
    if src_id:
        src = load_request(src_id)
        form = dict(src)
        drawings = [(d["drawing_no"], d["revision"], d["title"]) for d in
                    db.execute("SELECT * FROM drawings WHERE request_id=?", (src_id,)).fetchall()] or drawings
    return render_template("new_request.html", form=form, drawings=drawings, settings=s, allowed=allowed)


# ----------------------------------------------------------------------------
# View / approve / reject / withdraw
# ----------------------------------------------------------------------------
@app.route("/request/<int:req_id>")
@login_required()
def view_request(req_id):
    req = load_request(req_id)
    db = get_db()
    drawings = db.execute("SELECT * FROM drawings WHERE request_id=?", (req_id,)).fetchall()
    attachments = db.execute("SELECT * FROM attachments WHERE request_id=?", (req_id,)).fetchall()
    history = db.execute(
        """SELECT a.ts, a.action, a.details, u.full_name FROM audit a LEFT JOIN users u ON u.id=a.user_id
           WHERE a.request_id=? ORDER BY a.id""", (req_id,)).fetchall()
    # Earlier issues of the same drawing numbers: helps the lead catch a wrong revision
    previous = {}
    for d in drawings:
        previous[d["id"]] = db.execute(
            """SELECT d.revision, r.tr_no, r.party_name, r.sent_at, r.id FROM drawings d
               JOIN requests r ON r.id=d.request_id
               WHERE d.drawing_no=? AND r.status='sent' AND r.id<>? ORDER BY r.sent_at DESC LIMIT 5""",
            (d["drawing_no"], req_id)).fetchall()
    lead = g.user if g.user["role"] == "lead" else None
    has_saved_pw = bool(lead and lead["smtp_password_enc"])
    return render_template("request_detail.html", req=req, drawings=drawings, attachments=attachments,
                           history=history, previous=previous, can_approve=can_approve(req),
                           has_saved_pw=has_saved_pw, settings=get_settings(), google=is_google(get_settings()))


@app.route("/attachment/<int:att_id>")
@login_required()
def download_attachment(att_id):
    att = get_db().execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
    if att is None:
        abort(404)
    load_request(att["request_id"])   # permission check
    audit("downloaded attachment", att["request_id"], att["orig_name"])
    return send_file(os.path.join(UPLOAD_DIR, att["stored_name"]), as_attachment=True,
                     download_name=att["orig_name"])


def is_google(settings):
    host = settings.get("smtp_host", "").lower()
    return host.endswith("gmail.com") or host.endswith("googlemail.com")


def clean_mail_password(pw, settings):
    """Google shows app passwords as 'abcd efgh ijkl mnop'. The spaces are not part of it."""
    pw = pw or ""
    return re.sub(r"\s+", "", pw) if is_google(settings) else pw


def mail_error_text(exc, settings):
    text = str(exc)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        if is_google(settings):
            text += (" | Google did not accept the login. Use a 16-character APP PASSWORD, not your normal "
                     "Google password. Create it at myaccount.google.com/apppasswords (2-Step Verification "
                     "must be on). If that page says the setting is not available, the Google admin has to "
                     "allow app passwords.")
        else:
            text += " | Check the mail login name and password."
    return text


def smtp_username_for(user, settings):
    if settings["smtp_login_format"] == "localpart":
        return user["email"].split("@")[0]
    return user["email"]


@app.route("/request/<int:req_id>/approve", methods=["POST"])
@login_required("lead")
def approve_request(req_id):
    req = load_request(req_id)
    if not can_approve(req):
        abort(403)
    db = get_db()
    s = get_settings()
    f = request.form

    # The lead may correct the mail before sending
    errors = []
    e1, to_list = _validate_emails(f.get("to_emails", ""), "To", True)
    e2, cc_list = _validate_emails(f.get("cc_emails", ""), "CC", False)
    errors += e1 + e2
    subject, message = f.get("subject", "").strip(), f.get("message", "").strip()
    if not subject or not message:
        errors.append("Subject and message cannot be empty.")
    if f.get("checked") != "1":
        errors.append("Tick the confirmation box after checking drawings, revisions and recipients.")

    typed_password = clean_mail_password(f.get("mail_password", ""), s)
    password = typed_password
    if not password and g.user["smtp_password_enc"]:
        password = decrypt(g.user["smtp_password_enc"])
        if password is None:
            errors.append("Your saved mail password cannot be read. Enter it again.")
    if not password and s["smtp_auth"] == "1":
        errors.append("Enter your mail app password to send.")

    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("view_request", req_id=req_id))

    changes = []
    for col, new in (("to_emails", ", ".join(to_list)), ("cc_emails", ", ".join(cc_list)),
                     ("subject", subject), ("message", message)):
        if (req[col] or "") != new:
            changes.append(col)
    db.execute("UPDATE requests SET to_emails=?, cc_emails=?, subject=?, message=? WHERE id=?",
               (", ".join(to_list), ", ".join(cc_list), subject, message, req_id))
    db.commit()
    if changes:
        audit("edited by lead", req_id, "Changed: " + ", ".join(changes))

    req = load_request(req_id)
    drawings = db.execute("SELECT * FROM drawings WHERE request_id=?", (req_id,)).fetchall()
    attachments = db.execute("SELECT * FROM attachments WHERE request_id=?", (req_id,)).fetchall()
    engineer = db.execute("SELECT * FROM users WHERE id=?", (req["created_by"],)).fetchone()

    username = smtp_username_for(g.user, s)
    share = None
    if req["delivery"] == "link":
        if req["share_url"]:
            share = (req["share_url"], req["share_expires"])      # already uploaded in an earlier try
        else:
            try:
                if s["nas_enabled"] != "1":
                    raise nas.NasError("NAS link sending is switched off in Settings.")
                nas_pw = decrypt(s["nas_password_enc"]) if s["nas_password_enc"] else ""
                share = nas.publish_transmittal(
                    s, nas_pw or "", req["tr_no"],
                    [(a["orig_name"], os.path.join(UPLOAD_DIR, a["stored_name"])) for a in attachments])
            except Exception as exc:
                err = f"Upload to NAS failed, mail not sent: {exc}"
                db.execute("UPDATE requests SET status='failed', error=?, lead_id=? WHERE id=?",
                           (err[:800], g.user["id"], req_id))
                db.commit()
                audit("send failed", req_id, err[:800])
                flash(err, "error")
                return redirect(url_for("view_request", req_id=req_id))
            db.execute("UPDATE requests SET share_url=?, share_expires=? WHERE id=?", (share[0], share[1], req_id))
            db.commit()
            audit("uploaded to NAS", req_id, f"Link valid till {share[1]}: {share[0]}")
    try:
        msg, cc = mailer.build_message(req, drawings, attachments, g.user, engineer, s,
                                       lambda n: os.path.join(UPLOAD_DIR, n), share=share,
                                       logo=logo_path(s) if s["logo_in_email"] == "1" else None)
        recipients = list(dict.fromkeys(to_list + cc + ([g.user["email"]] if s["bcc_sender"] == "1" else [])))
        limit = int(s.get("max_recipients") or 100)
        if len(recipients) > limit:
            raise RuntimeError(f"{len(recipients)} recipients. The mail server allows only {limit} per mail. "
                               "Reduce the To/CC list.")
        mailer.send_message(msg, recipients, s, username, password, envelope_from=g.user["email"])
    except Exception as exc:
        err = mail_error_text(exc, s)
        db.execute("UPDATE requests SET status='failed', error=?, lead_id=? WHERE id=?",
                   (err[:800], g.user["id"], req_id))
        db.commit()
        audit("send failed", req_id, err[:800])
        flash(f"Mail was NOT sent. Error: {err}", "error")
        return redirect(url_for("view_request", req_id=req_id))

    if f.get("remember") == "1" and typed_password:
        db.execute("UPDATE users SET smtp_password_enc=? WHERE id=?", (encrypt(typed_password), g.user["id"]))
    db.execute("""UPDATE requests SET status='sent', lead_id=?, lead_remarks=?, error=NULL,
                  decided_at=?, sent_at=? WHERE id=?""",
               (g.user["id"], f.get("remarks", "").strip(), now(), now(), req_id))
    db.commit()
    audit("approved and sent", req_id, f"From {g.user['email']} to {', '.join(to_list)}; CC {', '.join(cc)}")
    warn = mailer.save_to_sent_folder(msg, s, username, password)
    if warn:
        audit("sent folder copy failed", req_id, warn)
        flash(warn, "error")
    flash(f"{req['tr_no']} sent to {', '.join(to_list)}.", "ok")
    return redirect(url_for("view_request", req_id=req_id))


@app.route("/request/<int:req_id>/reject", methods=["POST"])
@login_required("lead")
def reject_request(req_id):
    req = load_request(req_id)
    if not can_approve(req):
        abort(403)
    remarks = request.form.get("remarks", "").strip()
    if not remarks:
        flash("Write the reason for rejection so the engineer can correct it.", "error")
        return redirect(url_for("view_request", req_id=req_id))
    db = get_db()
    db.execute("UPDATE requests SET status='rejected', lead_id=?, lead_remarks=?, decided_at=? WHERE id=?",
               (g.user["id"], remarks, now(), req_id))
    db.commit()
    audit("rejected", req_id, remarks)
    flash(f"{req['tr_no']} returned to the engineer.", "ok")
    return redirect(url_for("dashboard"))


@app.route("/request/<int:req_id>/withdraw", methods=["POST"])
@login_required()
def withdraw_request(req_id):
    req = load_request(req_id)
    if req["created_by"] != g.user["id"] or req["status"] not in ("pending", "failed"):
        abort(403)
    db = get_db()
    db.execute("UPDATE requests SET status='withdrawn', decided_at=? WHERE id=?", (now(), req_id))
    db.commit()
    audit("withdrawn", req_id)
    flash(f"{req['tr_no']} withdrawn.", "ok")
    return redirect(url_for("dashboard"))


# ----------------------------------------------------------------------------
# Lead: own mail password
# ----------------------------------------------------------------------------
@app.route("/my-mail", methods=["GET", "POST"])
@login_required("lead")
def my_mail():
    s = get_settings()
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "clear":
            db.execute("UPDATE users SET smtp_password_enc=NULL WHERE id=?", (g.user["id"],))
            db.commit()
            audit("mail password cleared")
            flash("Saved mail password removed. You will be asked for it each time you send.", "ok")
        else:
            pw = clean_mail_password(request.form.get("mail_password", ""), s)
            if not pw:
                flash("Enter your mail password.", "error")
                return redirect(url_for("my_mail"))
            try:
                mailer.test_login(s, smtp_username_for(g.user, s), pw)
            except Exception as exc:
                flash(f"Login to mail server failed: {mail_error_text(exc, s)}", "error")
                return redirect(url_for("my_mail"))
            if action == "save":
                db.execute("UPDATE users SET smtp_password_enc=? WHERE id=?", (encrypt(pw), g.user["id"]))
                db.commit()
                audit("mail password saved")
                flash("Mail login works. Password saved (encrypted).", "ok")
            else:
                flash("Mail login works.", "ok")
        return redirect(url_for("my_mail"))
    return render_template("my_mail.html", settings=s, username=smtp_username_for(g.user, s),
                           google=is_google(s))


# ----------------------------------------------------------------------------
# Register (log) and CSV export
# ----------------------------------------------------------------------------
def register_query():
    where, params = visible_requests_sql()
    a = request.args
    if a.get("region"):
        where += " AND r.region=?"; params.append(a["region"])
    if a.get("status"):
        where += " AND r.status=?"; params.append(a["status"])
    if a.get("from"):
        where += " AND substr(r.created_at,1,10)>=?"; params.append(a["from"])
    if a.get("to"):
        where += " AND substr(r.created_at,1,10)<=?"; params.append(a["to"])
    if a.get("q"):
        q = f"%{a['q'].strip()}%"
        where += """ AND (r.tr_no LIKE ? OR r.project LIKE ? OR r.party_name LIKE ? OR r.to_emails LIKE ?
                     OR EXISTS (SELECT 1 FROM drawings d WHERE d.request_id=r.id AND d.drawing_no LIKE ?))"""
        params += [q] * 5
    sql = f"""SELECT r.*, u.full_name AS engineer_name, l.full_name AS lead_name,
                (SELECT GROUP_CONCAT(d.drawing_no || ' R' || d.revision, '; ') FROM drawings d
                 WHERE d.request_id=r.id) AS drawing_list
              FROM requests r JOIN users u ON u.id=r.created_by LEFT JOIN users l ON l.id=r.lead_id
              WHERE {where} ORDER BY r.id DESC"""
    return get_db().execute(sql, params).fetchall()


@app.route("/register")
@login_required()
def register():
    return render_template("register.html", rows=register_query(), regions=regions_list(), args=request.args)


@app.route("/register.csv")
@login_required()
def register_csv():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["TR No", "Region", "Project", "External Party", "Purpose", "To", "CC", "Drawings",
                "Prepared By", "Approved By", "Status", "Submitted", "Sent", "Lead Remarks"])
    for r in register_query():
        w.writerow([r["tr_no"], r["region"], r["project"], r["party_name"], r["purpose"], r["to_emails"],
                    r["cc_emails"], r["drawing_list"], r["engineer_name"], r["lead_name"] or "", r["status"],
                    r["created_at"], r["sent_at"] or "", r["lead_remarks"] or ""])
    audit("exported register")
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=transmittal_register_{datetime.now():%Y%m%d}.csv"})


# ----------------------------------------------------------------------------
# Admin: users, settings, audit log
# ----------------------------------------------------------------------------
@app.route("/admin/users")
@login_required("admin")
def admin_users():
    users = get_db().execute("SELECT * FROM users ORDER BY active DESC, region, role, full_name").fetchall()
    return render_template("admin_users.html", users=users)


@app.route("/admin/users/new", methods=["GET", "POST"])
@app.route("/admin/users/<int:user_id>", methods=["GET", "POST"])
@login_required("admin")
def admin_user_form(user_id=None):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
    if user_id and user is None:
        abort(404)
    if request.method == "POST":
        f = request.form
        username = f.get("username", "").strip().lower()
        full_name, email = f.get("full_name", "").strip(), f.get("email", "").strip()
        role, region, designation = f.get("role"), f.get("region", "").strip(), f.get("designation", "").strip()
        password = f.get("password", "")
        active = 1 if f.get("active") == "1" else 0
        department = f.get("department", "").strip() if role == "dept" else ""
        perms = ",".join(p for p in ("production", "qvs", "circulation") if f.get("perm_" + p) == "1")
        errors = []
        if not re.match(r"^[a-z0-9._-]{3,30}$", username):
            errors.append("Username: 3 to 30 characters, letters, numbers, dot, dash or underscore.")
        if not full_name:
            errors.append("Full name is required.")
        if not EMAIL_RE.match(email):
            errors.append("Valid email is required.")
        if role not in ("engineer", "lead", "admin", "dept"):
            errors.append("Select a role.")
        if role in ("engineer", "lead") and region not in regions_list():
            errors.append("Engineers and leads must have a region.")
        if role == "dept" and department not in departments_list():
            errors.append("Department users must have a department.")
        if role == "dept" and region and region not in regions_list():
            errors.append("Unknown region.")
        if (not user and len(password) < 8) or (password and len(password) < 8):
            errors.append("Password must be at least 8 characters.")
        dup = db.execute("SELECT id FROM users WHERE username=? AND id<>?", (username, user_id or 0)).fetchone()
        if dup:
            errors.append("This username already exists.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("admin_user_form.html", user=f, is_new=user is None, regions=regions_list(),
                                   departments=departments_list())
        if user:
            db.execute("""UPDATE users SET username=?, full_name=?, email=?, role=?, region=?, designation=?, active=?,
                          department=?, release_perms=? WHERE id=?""",
                       (username, full_name, email, role, region, designation, active, department, perms, user_id))
            if email != user["email"]:
                db.execute("UPDATE users SET smtp_password_enc=NULL WHERE id=?", (user_id,))
            if password:
                db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(password), user_id))
            audit("user updated", details=f"{username} ({role}, {region or department}, release: {perms or '-'})"
                                          f"{' password reset' if password else ''}")
        else:
            db.execute("""INSERT INTO users(username, full_name, email, password_hash, role, region, designation,
                          active, created_at, department, release_perms) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (username, full_name, email, generate_password_hash(password), role, region, designation,
                        active, now(), department, perms))
            audit("user created", details=f"{username} ({role}, {region or department}, release: {perms or '-'})")
        db.commit()
        flash("User saved.", "ok")
        return redirect(url_for("admin_users"))
    return render_template("admin_user_form.html", user=user or {"active": 1}, is_new=user is None,
                           regions=regions_list(), departments=departments_list())


@app.route("/admin/settings", methods=["GET", "POST"])
@login_required("admin")
def admin_settings():
    db = get_db()
    if request.method == "POST":
        f = request.form
        checkboxes = ("smtp_auth", "smtp_verify_cert", "cc_engineer", "bcc_sender", "nas_enabled", "nas_verify_cert",
                      "logo_in_email")
        for key in DEFAULT_SETTINGS:
            if key in SECRET_SETTINGS:
                continue
            val = ("1" if f.get(key) == "1" else "0") if key in checkboxes else f.get(key, "").strip()
            db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, val))
        if f.get("nas_password"):
            db.execute("UPDATE settings SET value=? WHERE key='nas_password_enc'", (encrypt(f["nas_password"]),))
        if f.get("notify_password"):
            db.execute("UPDATE settings SET value=? WHERE key='notify_password_enc'", (encrypt(f["notify_password"]),))
        # Company logo
        up = request.files.get("logo")
        if f.get("remove_logo") == "1":
            db.execute("UPDATE settings SET value='' WHERE key='logo_file'")
            audit("uploaded logo removed, default logo in use")
        elif up and up.filename:
            ext = up.filename.rsplit(".", 1)[-1].lower() if "." in up.filename else ""
            data = up.read()
            if ext not in LOGO_EXT:
                flash("Logo must be a PNG or JPG file.", "error")
            elif len(data) > 1024 * 1024:
                flash("Logo file is too big. Use a file below 1 MB (a 400 to 600 px wide PNG is ideal).", "error")
            else:
                name = f"logo.{'jpg' if ext == 'jpeg' else ext}"
                for old in LOGO_EXT:
                    try:
                        os.remove(os.path.join(DATA_DIR, f"logo.{old}"))
                    except OSError:
                        pass
                with open(os.path.join(DATA_DIR, name), "wb") as out:
                    out.write(data)
                db.execute("UPDATE settings SET value=? WHERE key='logo_file'", (name,))
                audit("logo uploaded", details=up.filename)
        db.commit()
        audit("settings changed")
        flash("Settings saved.", "ok")
        if f.get("action") == "test_nas":
            s = get_settings()
            try:
                nas.test_connection(s, decrypt(s["nas_password_enc"]) or "" if s["nas_password_enc"] else "")
                flash("NAS login works.", "ok")
            except Exception as exc:
                flash(f"NAS test failed: {exc}", "error")
        return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", s=get_settings())


@app.route("/admin/audit")
@login_required("admin")
def admin_audit():
    rows = get_db().execute(
        """SELECT a.*, u.full_name, r.tr_no FROM audit a LEFT JOIN users u ON u.id=a.user_id
           LEFT JOIN requests r ON r.id=a.request_id ORDER BY a.id DESC LIMIT 500""").fetchall()
    return render_template("admin_audit.html", rows=rows)


DEFAULT_LOGO = os.path.join(BASE_DIR, "static", "logo.png")


def logo_path(settings=None):
    """Uploaded logo if any, else the company logo shipped with the app."""
    s = settings or get_settings()
    path = os.path.join(DATA_DIR, s["logo_file"]) if s["logo_file"] else ""
    if path and os.path.exists(path):
        return path
    return DEFAULT_LOGO if os.path.exists(DEFAULT_LOGO) else None


@app.route("/logo")
def logo():
    path = logo_path()
    if not path:
        abort(404)
    return send_file(path, max_age=300)


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", message="You do not have permission to open this page."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", message="Page not found."), 404


@app.errorhandler(413)
def too_large(_e):
    return render_template("error.html", message="Upload is too large."), 413


# ----------------------------------------------------------------------------
# Design output door: internal releases (production, BO/purchase, QVS, circulation)
# ----------------------------------------------------------------------------
import releases  # noqa: E402
releases.register(sys.modules[__name__])


# ----------------------------------------------------------------------------
# Command line: python app.py init
# ----------------------------------------------------------------------------
def cli_init():
    import getpass
    init_db()
    print(f"Database ready at {DB_PATH}")
    db = sqlite3.connect(DB_PATH)
    if db.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]:
        print("An admin user already exists. Nothing more to do.")
        return
    print("\nCreate the first admin user")
    username = input("Admin username: ").strip().lower()
    full_name = input("Full name: ").strip()
    email = input("Email: ").strip()
    while True:
        pw = getpass.getpass("Password (min 8 characters): ")
        if len(pw) >= 8 and pw == getpass.getpass("Repeat password: "):
            break
        print("Passwords do not match or too short. Try again.")
    db.execute("""INSERT INTO users(username, full_name, email, password_hash, role, region, active, created_at)
                  VALUES (?,?,?,?, 'admin', NULL, 1, ?)""",
               (username, full_name, email, generate_password_hash(pw), now()))
    db.commit()
    print(f"Admin '{username}' created. Now run:  python run_server.py")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        cli_init()
    elif len(sys.argv) > 1 and sys.argv[1] == "dev":
        init_db()
        app.run(host="127.0.0.1", port=5000, debug=True)
    else:
        print("Usage:\n  python app.py init   (first time setup)\n  python run_server.py (start the server)")
