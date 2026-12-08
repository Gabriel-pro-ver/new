import os, hmac, secrets, re
from contextlib import contextmanager
from datetime import date
from functools import wraps
from urllib.parse import urlparse
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "local-only-change-this-secret")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
                  PERMANENT_SESSION_LIFETIME=28800)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")

SUBJECTS = [
    "English Language", "Mathematics", "Biology", "Chemistry", "Physics",
    "Agriculture", "Commerce", "Economics", "Government", "Geography",
    "History", "Literature in English", "Christian Religious Studies",
    "Islamic Religious Studies", "Igbo Language", "Hausa Language", "Yoruba Language", "French", "Arabic",
    "Art", "Music", "Home Economics", "Principles of Accounts",
    "Computer Studies", "Physical and Health Education"
]

@contextmanager
def db():
    import psycopg
    from psycopg.rows import dict_row
    dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    conn = psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def run(conn, sql, params=()):
    return conn.execute(sql.replace("?", "%s"), params)

def init_db():
    if not DATABASE_URL:
        return
    with db() as conn:
        run(conn, """CREATE TABLE IF NOT EXISTS notes (
          id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, note_date DATE NOT NULL,
          url TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS subject TEXT NOT NULL DEFAULT 'General'")
        run(conn, """CREATE TABLE IF NOT EXISTS note_views (
          note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
          reader_id VARCHAR(80) NOT NULL,
          first_opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
          last_opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
          open_count BIGINT NOT NULL DEFAULT 1,
          PRIMARY KEY (note_id, reader_id)
        )""")

def csrf():
    if "_csrf" not in session: session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]
app.jinja_env.globals["csrf_token"] = csrf
app.jinja_env.globals["subject_options"] = SUBJECTS

def check_csrf():
    if not session.get("_csrf") or not hmac.compare_digest(session["_csrf"], request.form.get("_csrf", "")):
        abort(400, description="Security token expired. Refresh and try again.")

def admin_required(fn):
    @wraps(fn)
    def inner(*args, **kwargs):
        if not session.get("admin"): return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return inner

def valid_url(value):
    try:
        p = urlparse(value)
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception: return False

@app.get("/healthz")
def healthz(): return jsonify(status="ok")

@app.get("/")
def home(): return render_template("index.html")

@app.get("/subject/<subject>")
def subject_page(subject):
    if subject != "All subjects" and subject not in SUBJECTS:
        abort(404)
    return render_template("subject.html", subject=subject)

@app.get("/api/subjects")
def api_subjects():
    return jsonify(SUBJECTS)

@app.get("/api/notes")
def api_notes():
    with db() as conn:
        rows = run(conn, "SELECT id,title,note_date,url,subject FROM notes ORDER BY note_date DESC,id DESC").fetchall()
    return jsonify([{"id":r["id"],"title":r["title"],"note_date":r["note_date"].isoformat(),"url":r["url"],"subject":r["subject"]} for r in rows])

@app.post("/api/notes/<int:note_id>/opened")
def record_note_opened(note_id):
    payload = request.get_json(silent=True) or {}
    reader_id = str(payload.get("reader_id", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", reader_id):
        return jsonify(error="Invalid reader identifier"), 400
    with db() as conn:
        exists = run(conn, "SELECT id FROM notes WHERE id=?", (note_id,)).fetchone()
        if not exists:
            return jsonify(error="Study note not found"), 404
        run(conn, """INSERT INTO note_views(note_id, reader_id)
                     VALUES(?, ?)
                     ON CONFLICT(note_id, reader_id) DO UPDATE SET
                       last_opened_at=CURRENT_TIMESTAMP,
                       open_count=note_views.open_count + 1""",
            (note_id, reader_id))
    return jsonify(recorded=True), 200

@app.route("/admin/login", methods=["GET","POST"])
def login():
    if not ADMIN_PASSWORD: return render_template("login.html", setup_missing=True)
    if request.method == "POST":
        check_csrf()
        if hmac.compare_digest(request.form.get("password",""), ADMIN_PASSWORD):
            session.clear(); session["admin"] = True; session.permanent = True; csrf()
            return redirect(url_for("dashboard"))
        flash("Incorrect passcode.", "error")
    return render_template("login.html", setup_missing=False)

@app.post("/admin/logout")
@admin_required
def logout():
    check_csrf(); session.clear(); return redirect(url_for("home"))

@app.get("/admin")
@admin_required
def dashboard():
    with db() as conn:
        rows = run(conn, """SELECT n.id, n.title, n.note_date, n.url, n.description, n.subject,
                            COUNT(v.reader_id) AS reader_devices,
                            COALESCE(SUM(v.open_count), 0) AS total_opens,
                            MAX(v.last_opened_at) AS last_opened_at
                         FROM notes n
                         LEFT JOIN note_views v ON v.note_id = n.id
                         GROUP BY n.id
                         ORDER BY n.note_date DESC, n.id DESC""").fetchall()
    notes = []
    for r in rows:
        item = dict(r)
        item["note_date"] = item["note_date"].isoformat()
        notes.append(item)
    return render_template("admin.html", notes=notes)

@app.post("/admin/save")
@admin_required
def save():
    check_csrf()
    title=request.form.get("title","").strip(); dt=request.form.get("note_date","").strip()
    link=request.form.get("url","").strip(); desc=request.form.get("description","").strip()
    subject=request.form.get("subject","").strip()
    ident=request.form.get("id","").strip()
    try: day=date.fromisoformat(dt)
    except ValueError: flash("Choose a valid date.","error"); return redirect(url_for("dashboard"))
    if not title or len(title)>160 or not valid_url(link):
        flash("Enter a title (up to 160 characters) and a valid web link.","error")
        return redirect(url_for("dashboard"))
    if subject not in SUBJECTS:
        flash("Choose a subject before publishing the note.","error")
        return redirect(url_for("dashboard"))
    with db() as conn:
        if ident:
            run(conn,"UPDATE notes SET title=?,note_date=?,url=?,description=?,subject=? WHERE id=?",(title,day,link,desc[:1000],subject,ident))
            flash("Note updated.","success")
        else:
            run(conn,"INSERT INTO notes(title,note_date,url,description,subject) VALUES(?,?,?,?,?)",(title,day,link,desc[:1000],subject))
            flash("Note published.","success")
    return redirect(url_for("dashboard"))

@app.post("/admin/bulk-subject")
@admin_required
def bulk_subject():
    check_csrf()
    raw_ids = request.form.getlist("note_ids")
    subject = request.form.get("bulk_subject", "").strip()
    if subject not in SUBJECTS:
        flash("Choose a valid subject for the selected notes.", "error")
        return redirect(url_for("dashboard"))
    note_ids = []
    for raw_id in raw_ids:
        try:
            note_ids.append(int(raw_id))
        except (TypeError, ValueError):
            continue
    if not note_ids:
        flash("Select at least one note to move.", "error")
        return redirect(url_for("dashboard"))
    with db() as conn:
        for note_id in note_ids:
            run(conn, "UPDATE notes SET subject=? WHERE id=?", (subject, note_id))
    flash(f"{len(note_ids)} note(s) moved to {subject}.", "success")
    return redirect(url_for("dashboard"))

@app.post("/admin/delete/<int:ident>")
@admin_required
def delete(ident):
    check_csrf()
    with db() as conn: run(conn,"DELETE FROM notes WHERE id=?",(ident,))
    flash("Note deleted.","success"); return redirect(url_for("dashboard"))

@app.errorhandler(400)
def bad_request(error): return render_template("error.html",code=400,message=getattr(error,"description","Refresh and try again.")),400
@app.errorhandler(404)
def not_found(error): return render_template("error.html",code=404,message="That page was not found."),404

init_db()
