# Study Notes

A responsive Flask app for sharing dated ChatGPT study links.

## Render settings
- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`
- Required environment variables: `ADMIN_PASSWORD`, `SECRET_KEY`, `DATABASE_URL`

Set all secrets only in the Render service environment. Do not commit credentials to this repository.

The app uses PostgreSQL when `DATABASE_URL` is configured. Reader mode is read-only and remembers its choice in the browser. Admin writes require a server-side authenticated session and CSRF token.
