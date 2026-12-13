-- Learner feedback and follow-up requests for Hexagon.
-- The Flask server uses the Supabase service-role key; it is never exposed to students.

create table if not exists public.explanation_feedback (
    id uuid primary key default gen_random_uuid(),
    note_id bigint not null,
    note_title text not null,
    subject text not null,
    topic_tag text not null default '',
    reader_id varchar(80) not null,
    rating text not null check (
        rating in ('very_helpful', 'somewhat_helpful', 'still_dont_understand')
    ),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint explanation_feedback_note_reader_unique unique (note_id, reader_id)
);

create table if not exists public.explanation_requests (
    id uuid primary key default gen_random_uuid(),
    note_id bigint not null,
    note_title text not null,
    subject text not null,
    topic_tag text not null default '',
    reader_id varchar(80) not null,
    request_kind text not null check (
        request_kind in ('more_detail', 'different_approach', 'question')
    ),
    message text not null check (char_length(message) between 3 and 1200),
    created_at timestamptz not null default now()
);

create table if not exists public.course_topic_suggestions (
    id uuid primary key default gen_random_uuid(),
    source_note_id bigint,
    subject text not null,
    class_level text not null default '',
    topic text not null check (char_length(topic) between 2 and 120),
    reader_id varchar(80) not null,
    created_at timestamptz not null default now()
);

create index if not exists explanation_feedback_note_created_idx
    on public.explanation_feedback (note_id, created_at desc);
create index if not exists explanation_requests_created_idx
    on public.explanation_requests (created_at desc);
create index if not exists course_topic_suggestions_subject_created_idx
    on public.course_topic_suggestions (subject, created_at desc);

alter table public.explanation_feedback enable row level security;
alter table public.explanation_requests enable row level security;
alter table public.course_topic_suggestions enable row level security;

-- All requests pass through the Flask server. Browser clients receive no direct table access.
revoke all on table public.explanation_feedback from anon, authenticated;
revoke all on table public.explanation_requests from anon, authenticated;
revoke all on table public.course_topic_suggestions from anon, authenticated;

grant all on table public.explanation_feedback to service_role;
grant all on table public.explanation_requests to service_role;
grant all on table public.course_topic_suggestions to service_role;
