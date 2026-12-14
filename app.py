import os, hmac, secrets, re
from contextlib import contextmanager
from datetime import date
from functools import wraps
from urllib.parse import urlparse
from datetime import datetime, timezone
from feedback_store import (
    is_configured as feedback_store_configured,
    insert_row as feedback_insert_row,
    upsert_row as feedback_upsert_row,
    too_many_recent_submissions,
    get_admin_context as feedback_admin_context,
)
from image_store import (
    MAX_IMAGE_BYTES,
    ImageStoreError,
    upload_note_image,
)
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "local-only-change-this-secret")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
                  PERMANENT_SESSION_LIFETIME=28800)
app.config["MAX_CONTENT_LENGTH"] = MAX_IMAGE_BYTES + (1024 * 1024)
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
CLASS_LEVELS = [
    "Primary 1", "Primary 2", "Primary 3", "Primary 4", "Primary 5", "Primary 6",
    "JSS 1", "JSS 2", "JSS 3", "SSS 1", "SSS 2", "SSS 3", "General"
]
EXAM_TYPES = ["General", "JAMB", "WAEC", "NECO", "Post-UTME", "Other"]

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
          url TEXT, description TEXT NOT NULL DEFAULT '',
          created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS subject TEXT NOT NULL DEFAULT 'General'")
        run(conn, "ALTER TABLE notes ALTER COLUMN url DROP NOT NULL")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS content TEXT NOT NULL DEFAULT ''")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'published'")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS topic_tag TEXT NOT NULL DEFAULT ''")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS class_level TEXT NOT NULL DEFAULT ''")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS exam_type TEXT NOT NULL DEFAULT ''")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS subtitle TEXT NOT NULL DEFAULT ''")
        run(conn, "ALTER TABLE notes ADD COLUMN IF NOT EXISTS student_description TEXT NOT NULL DEFAULT ''")
        run(conn, """CREATE TABLE IF NOT EXISTS note_views (
          note_id BIGINT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
          reader_id VARCHAR(80) NOT NULL,
          first_opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
          last_opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
          open_count BIGINT NOT NULL DEFAULT 1,
          PRIMARY KEY (note_id, reader_id)
        )""")

def csrf():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]

app.jinja_env.globals["csrf_token"] = csrf
app.jinja_env.globals["subject_options"] = SUBJECTS
app.jinja_env.globals["class_level_options"] = CLASS_LEVELS
app.jinja_env.globals["exam_type_options"] = EXAM_TYPES

def check_csrf():
    if not session.get("_csrf") or not hmac.compare_digest(session["_csrf"], request.form.get("_csrf", "")):
        abort(400, description="Security token expired. Refresh and try again.")

def admin_required(fn):
    @wraps(fn)
    def inner(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return inner

def valid_url(value):
    try:
        p = urlparse(value)
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False

@app.get("/favicon.ico")
def favicon():
    return redirect(url_for("static", filename="favicon.svg") + "?v=2")

@app.get("/healthz")
def healthz():
    return jsonify(status="ok")

@app.get("/")
def home():
    return render_template("index.html")

@app.get("/subject/<subject>")
def subject_page(subject):
    if subject != "All subjects" and subject not in SUBJECTS:
        abort(404)
    return render_template("subject.html", subject=subject)

@app.get("/note/<int:note_id>")
def note_page(note_id):
    with db() as conn:
        note = run(conn, """SELECT id,title,note_date,url,subject,content,topic_tag,class_level,exam_type,
                                   subtitle,student_description
                            FROM notes WHERE id=? AND status='published'""", (note_id,)).fetchone()
    if not note:
        abort(404)
    note = dict(note)
    note["note_date"] = note["note_date"].isoformat()
    return render_template("note.html", note=note, feedback_enabled=feedback_store_configured())

@app.get("/api/subjects")
def api_subjects():
    return jsonify(SUBJECTS)

@app.get("/api/notes")
def api_notes():
    with db() as conn:
        rows = run(conn, """SELECT id,title,note_date,url,subject,content,topic_tag,class_level,exam_type,
                                   subtitle,student_description
                            FROM notes WHERE status='published'
                            ORDER BY note_date DESC,id DESC""").fetchall()
    return jsonify([{
        "id": r["id"], "title": r["title"],
        "note_date": r["note_date"].isoformat(), "url": r["url"],
        "subject": r["subject"], "has_content": bool(r["content"].strip()),
        "excerpt": (r["student_description"] or r["content"].strip()[:220]),
        "subtitle": r["subtitle"], "student_description": r["student_description"],
        "topic_tag": r["topic_tag"], "class_level": r["class_level"],
        "exam_type": r["exam_type"]
    } for r in rows])

@app.post("/api/notes/<int:note_id>/opened")
def record_note_opened(note_id):
    payload = request.get_json(silent=True) or {}
    reader_id = str(payload.get("reader_id", ""))
    if not valid_reader_id(reader_id):
        return jsonify(error="Invalid reader identifier"), 400
    with db() as conn:
        exists = run(conn, "SELECT id FROM notes WHERE id=? AND status='published'", (note_id,)).fetchone()
        if not exists:
            return jsonify(error="Study note not found"), 404
        run(conn, """INSERT INTO note_views(note_id, reader_id)
                     VALUES(?, ?)
                     ON CONFLICT(note_id, reader_id) DO UPDATE SET
                       last_opened_at=CURRENT_TIMESTAMP,
                       open_count=note_views.open_count + 1""",
            (note_id, reader_id))
    return jsonify(recorded=True), 200


def valid_reader_id(reader_id):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{20,80}", str(reader_id or "")))


def published_note_context(note_id):
    with db() as conn:
        row = run(conn, """SELECT id,title,subject,topic_tag,class_level
                           FROM notes WHERE id=? AND status='published'""",
                  (note_id,)).fetchone()
    return dict(row) if row else None


@app.post("/api/notes/<int:note_id>/feedback")
def submit_explanation_feedback(note_id):
    if not feedback_store_configured():
        return jsonify(error="Feedback is temporarily unavailable."), 503
    payload = request.get_json(silent=True) or {}
    reader_id = str(payload.get("reader_id", ""))
    rating = str(payload.get("rating", ""))
    allowed_ratings = {"very_helpful", "somewhat_helpful", "still_dont_understand"}
    if not valid_reader_id(reader_id):
        return jsonify(error="Please refresh the page and try again."), 400
    if rating not in allowed_ratings:
        return jsonify(error="Choose one of the feedback options."), 400

    note = published_note_context(note_id)
    if not note:
        return jsonify(error="Study material not found."), 404

    now = datetime.now(timezone.utc).isoformat()
    try:
        feedback_upsert_row("explanation_feedback", {
            "note_id": note["id"],
            "note_title": note["title"],
            "subject": note["subject"],
            "topic_tag": note.get("topic_tag") or "",
            "reader_id": reader_id,
            "rating": rating,
            "updated_at": now,
        }, "note_id,reader_id")
    except Exception:
        app.logger.exception("Unable to save explanation feedback")
        return jsonify(error="We could not save your feedback. Please try again."), 502
    return jsonify(saved=True), 200


@app.post("/api/notes/<int:note_id>/explanation-requests")
def submit_explanation_request(note_id):
    if not feedback_store_configured():
        return jsonify(error="Requests are temporarily unavailable."), 503
    payload = request.get_json(silent=True) or {}
    reader_id = str(payload.get("reader_id", ""))
    message = str(payload.get("message", "")).strip()
    request_kind = str(payload.get("request_kind", ""))
    allowed_kinds = {"more_detail", "different_approach", "question"}

    if not valid_reader_id(reader_id):
        return jsonify(error="Please refresh the page and try again."), 400
    if request_kind not in allowed_kinds:
        return jsonify(error="Choose what kind of help you need."), 400
    if len(message) < 3 or len(message) > 1200:
        return jsonify(error="Please enter a message between 3 and 1,200 characters."), 400

    note = published_note_context(note_id)
    if not note:
        return jsonify(error="Study material not found."), 404

    try:
        if too_many_recent_submissions("explanation_requests", reader_id, limit=4, window_minutes=60):
            return jsonify(error="You have sent several requests recently. Please try again later."), 429
        feedback_insert_row("explanation_requests", {
            "note_id": note["id"],
            "note_title": note["title"],
            "subject": note["subject"],
            "topic_tag": note.get("topic_tag") or "",
            "reader_id": reader_id,
            "request_kind": request_kind,
            "message": message,
        })
    except Exception:
        app.logger.exception("Unable to save explanation request")
        return jsonify(error="We could not send your request. Please try again."), 502
    return jsonify(saved=True), 201


@app.post("/api/topic-suggestions")
def submit_topic_suggestion():
    if not feedback_store_configured():
        return jsonify(error="Topic suggestions are temporarily unavailable."), 503
    payload = request.get_json(silent=True) or {}
    reader_id = str(payload.get("reader_id", ""))
    topic = str(payload.get("topic", "")).strip()
    source_note_id = payload.get("source_note_id")

    if not valid_reader_id(reader_id):
        return jsonify(error="Please refresh the page and try again."), 400
    if len(topic) < 2 or len(topic) > 120:
        return jsonify(error="Enter a topic between 2 and 120 characters."), 400

    try:
        if source_note_id is None:
            return jsonify(error="The study material context is missing."), 400
        note = published_note_context(int(source_note_id))
        if not note:
            return jsonify(error="Study material not found."), 404
        if too_many_recent_submissions("course_topic_suggestions", reader_id, limit=4, window_minutes=60):
            return jsonify(error="You have sent several suggestions recently. Please try again later."), 429
        feedback_insert_row("course_topic_suggestions", {
            "source_note_id": note["id"],
            "subject": note["subject"],
            "class_level": note.get("class_level") or "",
            "topic": topic,
            "reader_id": reader_id,
        })
    except (TypeError, ValueError):
        return jsonify(error="Invalid study material reference."), 400
    except Exception:
        app.logger.exception("Unable to save topic suggestion")
        return jsonify(error="We could not send your suggestion. Please try again."), 502
    return jsonify(saved=True), 201


@app.route("/admin/login", methods=["GET","POST"])
def login():
    if not ADMIN_PASSWORD:
        return render_template("login.html", setup_missing=True)
    if request.method == "POST":
        check_csrf()
        if hmac.compare_digest(request.form.get("password",""), ADMIN_PASSWORD):
            session.clear()
            session["admin"] = True
            session.permanent = True
            csrf()
            return redirect(url_for("dashboard"))
        flash("Incorrect passcode.", "error")
    return render_template("login.html", setup_missing=False)

@app.post("/admin/logout")
@admin_required
def logout():
    check_csrf()
    session.clear()
    return redirect(url_for("home"))

@app.get("/admin")
@admin_required
def dashboard():
    with db() as conn:
        rows = run(conn, """SELECT n.id, n.title, n.note_date, n.url, n.content, n.description,
                                   n.subtitle, n.student_description,
                                   n.subject, n.status, n.topic_tag, n.class_level, n.exam_type,
                                   COUNT(DISTINCT v.reader_id) AS reader_devices,
                                   COALESCE(SUM(v.open_count), 0) AS total_opens,
                                   MAX(v.last_opened_at) AS last_opened_at
                            FROM notes n
                            LEFT JOIN note_views v ON v.note_id = n.id
                            GROUP BY n.id
                            ORDER BY n.note_date DESC, n.id DESC""").fetchall()
        unique_readers = run(conn, """SELECT COUNT(DISTINCT v.reader_id) AS total
                                      FROM note_views v
                                      JOIN notes n ON n.id=v.note_id
                                      WHERE n.status='published'""").fetchone()["total"]
        subject_stats = run(conn, """SELECT n.subject,
                                            COUNT(DISTINCT n.id) AS note_count,
                                            COALESCE(SUM(v.opens), 0) AS total_opens
                                     FROM notes n
                                     LEFT JOIN (
                                       SELECT note_id, SUM(open_count) AS opens
                                       FROM note_views GROUP BY note_id
                                     ) v ON v.note_id=n.id
                                     WHERE n.status='published'
                                     GROUP BY n.subject
                                     ORDER BY total_opens DESC, note_count DESC, n.subject
                                     LIMIT 6""").fetchall()
        recent_activity = run(conn, """SELECT n.title, n.subject, v.reader_id,
                                              v.open_count, v.last_opened_at
                                       FROM note_views v
                                       JOIN notes n ON n.id=v.note_id
                                       WHERE n.status='published'
                                       ORDER BY v.last_opened_at DESC
                                       LIMIT 8""").fetchall()
    notes = []
    for row in rows:
        item = dict(row)
        item["note_date"] = item["note_date"].isoformat()
        notes.append(item)
    published_count = sum(1 for n in notes if n["status"] == "published")
    draft_count = sum(1 for n in notes if n["status"] == "draft")
    total_opens = sum(int(n["total_opens"] or 0) for n in notes if n["status"] == "published")
    top_notes = sorted(
        [n for n in notes if n["status"] == "published" and n["total_opens"] > 0],
        key=lambda n: n["total_opens"], reverse=True
    )[:5]
    learner_feedback = feedback_admin_context()
    return render_template(
        "admin.html", notes=notes, published_count=published_count,
        draft_count=draft_count, total_opens=total_opens,
        unique_readers=unique_readers, subject_stats=subject_stats,
        top_notes=top_notes, recent_activity=recent_activity,
        **learner_feedback
    )

@app.post("/admin/upload-image")
@admin_required
def upload_admin_note_image():
    check_csrf()
    uploaded = request.files.get("image")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Choose an image to upload."), 400

    content_type = (uploaded.mimetype or "").lower()
    image_data = uploaded.stream.read(MAX_IMAGE_BYTES + 1)
    try:
        image_url = upload_note_image(image_data, content_type)
    except ImageStoreError as error:
        app.logger.warning("Study note image upload failed: %s", error)
        return jsonify(error=str(error)), 502

    return jsonify(url=image_url), 201


@app.post("/admin/save")
@admin_required
def save():
    check_csrf()
    title = request.form.get("title", "").strip()
    dt = request.form.get("note_date", "").strip()
    link = request.form.get("url", "").strip()
    content = request.form.get("content", "").strip()
    desc = request.form.get("description", "").strip()
    subtitle = request.form.get("subtitle", "").strip()
    student_description = request.form.get("student_description", "").strip()
    subject = request.form.get("subject", "").strip()
    topic_tag = request.form.get("topic_tag", "").strip()
    class_level = request.form.get("class_level", "").strip()
    exam_type = request.form.get("exam_type", "").strip()
    status = request.form.get("status", "published").strip()
    ident = request.form.get("id", "").strip()

    try:
        day = date.fromisoformat(dt)
    except ValueError:
        flash("Choose a valid date.", "error")
        return redirect(url_for("dashboard"))

    if not title or len(title) > 160:
        flash("Enter a title (up to 160 characters).", "error")
        return redirect(url_for("dashboard"))
    if subject not in SUBJECTS:
        flash("Choose a subject before saving the material.", "error")
        return redirect(url_for("dashboard"))
    if status not in ("draft", "published"):
        flash("Choose Draft or Published.", "error")
        return redirect(url_for("dashboard"))
    if link and not valid_url(link):
        flash("The external link must be a valid http or https URL.", "error")
        return redirect(url_for("dashboard"))
    if not content and not link:
        flash("Add the note text, an external link, or both before saving.", "error")
        return redirect(url_for("dashboard"))
    if len(content) > 100000:
        flash("The study note is too long. Please keep it under 100,000 characters.", "error")
        return redirect(url_for("dashboard"))
    if len(topic_tag) > 120:
        flash("Keep the topic tag under 120 characters.", "error")
        return redirect(url_for("dashboard"))
    if len(subtitle) > 180:
        flash("Keep the subtitle under 180 characters.", "error")
        return redirect(url_for("dashboard"))
    if len(student_description) > 1200:
        flash("Keep the learner-facing description under 1,200 characters.", "error")
        return redirect(url_for("dashboard"))
    if class_level and class_level not in CLASS_LEVELS:
        flash("Choose a valid class level.", "error")
        return redirect(url_for("dashboard"))
    if exam_type and exam_type not in EXAM_TYPES:
        flash("Choose a valid exam category.", "error")
        return redirect(url_for("dashboard"))

    with db() as conn:
        if ident:
            run(conn, """UPDATE notes
                         SET title=?, note_date=?, url=?, content=?, description=?, subtitle=?,
                             student_description=?, subject=?, status=?, topic_tag=?, class_level=?, exam_type=?
                         WHERE id=?""",
                (title, day, link or None, content, desc[:1000], subtitle[:180],
                 student_description[:1200], subject, status, topic_tag, class_level, exam_type, ident))
            flash("Material saved as a draft." if status == "draft" else "Material published.", "success")
        else:
            run(conn, """INSERT INTO notes
                         (title,note_date,url,content,description,subtitle,student_description,
                          subject,status,topic_tag,class_level,exam_type)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (title, day, link or None, content, desc[:1000], subtitle[:180],
                 student_description[:1200], subject, status, topic_tag, class_level, exam_type))
            flash("Draft saved. Students cannot see it yet." if status == "draft" else "Material published.", "success")
    return redirect(url_for("dashboard"))

@app.post("/admin/bulk-subject")
@admin_required
def bulk_subject():
    check_csrf()
    raw_ids = request.form.getlist("note_ids")
    subject = request.form.get("bulk_subject", "").strip()
    if subject not in SUBJECTS:
        flash("Choose a valid subject for the selected materials.", "error")
        return redirect(url_for("dashboard"))
    note_ids = []
    for raw_id in raw_ids:
        try:
            note_ids.append(int(raw_id))
        except (TypeError, ValueError):
            continue
    if not note_ids:
        flash("Select at least one material to move.", "error")
        return redirect(url_for("dashboard"))
    with db() as conn:
        for note_id in note_ids:
            run(conn, "UPDATE notes SET subject=? WHERE id=?", (subject, note_id))
    flash(f"{len(note_ids)} material(s) moved to {subject}.", "success")
    return redirect(url_for("dashboard"))

@app.post("/admin/delete/<int:ident>")
@admin_required
def delete(ident):
    check_csrf()
    with db() as conn:
        run(conn, "DELETE FROM notes WHERE id=?", (ident,))
    flash("Material deleted.", "success")
    return redirect(url_for("dashboard"))

@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", code=400,
                           message=getattr(error, "description", "Refresh and try again.")), 400

@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", code=404, message="That page was not found."), 404

init_db()
