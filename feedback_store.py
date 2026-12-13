"""Supabase-backed storage for anonymous learner feedback."""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")


class FeedbackStoreError(RuntimeError):
    """Raised when Supabase cannot store or return learner feedback."""


def is_configured():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def _request(table, method="GET", params=None, payload=None, prefer=None):
    if not is_configured():
        raise FeedbackStoreError("Supabase feedback storage is not configured.")

    query = urllib.parse.urlencode(params or {}, doseq=True)
    url = f"{SUPABASE_URL}/rest/v1/{urllib.parse.quote(table, safe='')}"
    if query:
        url = f"{url}?{query}"

    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "Accept": "application/json",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if prefer:
        headers["Prefer"] = prefer

    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        logger.error("Supabase request failed (%s): %s", error.code, detail[:1200])
        raise FeedbackStoreError("Supabase could not process the feedback request.") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        logger.error("Supabase connection failed: %s", error)
        raise FeedbackStoreError("Supabase could not be reached.") from error

    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def insert_row(table, payload):
    return _request(table, method="POST", payload=payload, prefer="return=minimal")


def upsert_row(table, payload, conflict_columns):
    return _request(
        table,
        method="POST",
        params={"on_conflict": conflict_columns},
        payload=payload,
        prefer="resolution=merge-duplicates,return=minimal",
    )


def too_many_recent_submissions(table, reader_id, limit=4, window_minutes=60):
    from datetime import datetime, timedelta, timezone

    since = (datetime.now(timezone.utc) - timedelta(minutes=window_minutes)).isoformat()
    rows = _request(
        table,
        method="GET",
        params={
            "select": "id",
            "reader_id": f"eq.{reader_id}",
            "created_at": f"gte.{since}",
            "limit": str(limit),
        },
    )
    return len(rows or []) >= limit


def get_admin_context():
    empty = {
        "feedback_store_enabled": is_configured(),
        "feedback_store_error": "",
        "feedback_total": 0,
        "feedback_by_note": [],
        "rating_totals": {
            "very_helpful": 0,
            "somewhat_helpful": 0,
            "still_dont_understand": 0,
        },
        "explanation_request_total": 0,
        "recent_explanation_requests": [],
        "topic_suggestion_total": 0,
        "recent_topic_suggestions": [],
    }
    if not is_configured():
        empty["feedback_store_error"] = (
            "Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to the Render environment, "
            "then run the Supabase migration in supabase/migrations."
        )
        return empty

    try:
        feedback = _request(
            "explanation_feedback",
            params={
                "select": "note_id,note_title,subject,topic_tag,rating,created_at",
                "order": "created_at.desc",
                "limit": "1000",
            },
        ) or []
        requests = _request(
            "explanation_requests",
            params={
                "select": "id,note_id,note_title,subject,topic_tag,request_kind,message,created_at",
                "order": "created_at.desc",
                "limit": "100",
            },
        ) or []
        suggestions = _request(
            "course_topic_suggestions",
            params={
                "select": "id,source_note_id,subject,class_level,topic,created_at",
                "order": "created_at.desc",
                "limit": "100",
            },
        ) or []

        groups = {}
        rating_totals = {
            "very_helpful": 0,
            "somewhat_helpful": 0,
            "still_dont_understand": 0,
        }
        for row in feedback:
            rating = row.get("rating", "")
            if rating not in rating_totals:
                continue
            rating_totals[rating] += 1
            key = str(row.get("note_id"))
            if key not in groups:
                groups[key] = {
                    "note_id": row.get("note_id"),
                    "title": row.get("note_title") or "Untitled material",
                    "subject": row.get("subject") or "General",
                    "topic_tag": row.get("topic_tag") or "",
                    "total": 0,
                    "very_helpful": 0,
                    "somewhat_helpful": 0,
                    "still_dont_understand": 0,
                }
            groups[key][rating] += 1
            groups[key]["total"] += 1

        feedback_by_note = sorted(
            groups.values(),
            key=lambda item: (item["total"], item["still_dont_understand"]),
            reverse=True,
        )[:8]

        request_labels = {
            "more_detail": "More detail requested",
            "different_approach": "Different explanation requested",
            "question": "Question about this explanation",
        }
        recent_requests = []
        for row in requests[:12]:
            item = dict(row)
            item["request_label"] = request_labels.get(
                item.get("request_kind"), "Explanation request"
            )
            recent_requests.append(item)

        empty.update({
            "feedback_total": len(feedback),
            "feedback_by_note": feedback_by_note,
            "rating_totals": rating_totals,
            "explanation_request_total": len(requests),
            "recent_explanation_requests": recent_requests,
            "topic_suggestion_total": len(suggestions),
            "recent_topic_suggestions": suggestions[:12],
        })
        return empty
    except FeedbackStoreError as error:
        logger.exception("Could not load learner feedback from Supabase")
        empty["feedback_store_error"] = str(error)
        return empty
