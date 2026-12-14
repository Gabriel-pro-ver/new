# Study Notes

A responsive Flask app for sharing dated ChatGPT study links.

## Render settings
- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`
- Required environment variables: `ADMIN_PASSWORD`, `SECRET_KEY`, `DATABASE_URL`

Set all secrets only in the Render service environment. Do not commit credentials to this repository.

The app uses PostgreSQL when `DATABASE_URL` is configured. Reader mode is read-only and remembers its choice in the browser. Admin writes require a server-side authenticated session and CSRF token.


## Learner feedback (Supabase)

The study library and note-open tracking remain on the existing PostgreSQL connection. Learner ratings, requests for another explanation, and topic suggestions are stored in Supabase.

1. Run the SQL file at supabase/migrations/202612130001_learning_feedback.sql in the Supabase SQL Editor.
2. In the Render web service, add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY as environment variables.
3. Keep the service-role key server-side. Do not add it to browser JavaScript or commit it to this repository.
4. Redeploy the Render service. The feedback area appears at the bottom of published study notes once the Supabase connection is configured.

Students submit through the Flask API using an anonymous reader-device identifier. Ratings are limited to one current response per reader and study note; a learner can change their rating by submitting again from the same browser.


### Learner-facing material pages

Every published material now opens on a Hexagon landing page first. Add an optional learner-facing subtitle and description in the admin composer; these are shown separately from the private staff note. The landing page contains the action link to the external ChatGPT resource, any native study note, and the learner feedback/request forms below the learning content.


### Formatted study content

Study note content is rendered from Markdown with GitHub-flavoured tables and lists. Tab-separated rows pasted from a table are converted into a formatted table. LaTeX inline and display expressions are typeset with MathJax. Rendered Markdown is sanitized in the browser before display.

Images can be added directly inside a study note. In the admin editor, place the cursor between the relevant sections and select **Insert image**, or paste an image copied from ChatGPT into the note field. Images are uploaded to the public `hexagon-note-images` Supabase Storage bucket (created automatically on first upload) and inserted as Markdown at the cursor position. Supported formats are PNG, JPG, WebP and GIF, up to 8 MB each.
