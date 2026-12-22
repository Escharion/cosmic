# Cosmic Ink

Cosmic Ink is a candlelit poetry library: readers can discover and read portrait-format volumes, save favorites to **My Collection**, choose whether their collection is public, and receive in-app notices when new books are published. Readers can also send private messages to the keeper through the **Scroll** tab. Scrolls are tied to the sender's account and are visible only in the admin Scriptorium inbox. Account Settings keeps profile details, collection privacy, sign-out, and account deletion together. Readers can upload a profile image or provide an image URL.

The keeper's Scriptorium includes a portrait manuscript editor with cover preview and image uploads, multi-page writing desk, text-color and inline formatting tools, a published-books list, and a Scroll inbox with unread tracking. Admin analytics include registered readers, recent signups, daily/weekly/monthly active readers, published volumes and drafts, saved books, reads, public collections, received and unread messages, average engagement, seven-day activity, category performance, top-read and top-saved volumes, and recent readers. The configured admin account cannot be deleted from Account Settings.

Administrators can reset analytics from the Scriptorium without deleting accounts, books, saved collections, or received Scroll messages; activity is measured from the reset time onward. Deleting a book permanently removes it and its pages, saved-collection entries, and reading history. The writing desk offers automatic cover designs or custom PNG, JPEG, and WebP cover uploads under 1 MB, as well as HTTPS image URLs. Volumes created in the Scriptorium are credited to Emmanuel.

The application uses a small FastAPI backend, SQLite persistence, and a dependency-light HTML/CSS/JavaScript frontend. No frontend build step or UI framework is required.

## Run locally

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Edit `.env` and set a unique `ADMIN_PASSWORD` before starting. The admin account is created on first startup from `ADMIN_USERNAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD`. The application never stores the admin password in source code. If an account already exists for the configured username or email and is not an admin, startup stops rather than silently granting privileges.

```sh
python -m uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>. The database is created at `data/cosmic_ink.db`; change `DATABASE_PATH` to choose another location. Four sample poetry volumes are added to an empty library on first start.

## Production notes

- Set `COOKIE_SECURE=true` when serving over HTTPS. Keep `.env`, the SQLite database, and backups out of source control.
- Supply `ADMIN_USERNAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` through the deployment platform's secret manager; do not check credentials into source control.
- Session cookies are HttpOnly, SameSite=Lax, and backed by random, hashed, expiring database tokens.
- Serve behind a TLS-terminating reverse proxy, restrict database file access, and arrange encrypted backups and monitoring. SQLite is intended for a single application instance; move to a managed database before scaling horizontally.
- Book page markup is restricted to a small formatting allowlist before it is saved. Profile image uploads are limited to 1 MB.
- Readers can permanently delete their own account after confirming their password and typing `DELETE`. This removes their profile, saved collection, and sessions; the admin account is protected. Reading events are retained without their former user association for aggregate analytics.

### Vercel deployment

The repository includes `vercel.json` for routing FastAPI through the Vercel Python runtime. Vercel's serverless filesystem is ephemeral, so configure a persistent Neon Postgres database:

1. Create a Neon project and copy its pooled Postgres connection string.
2. In Vercel, open the project **Settings → Environment Variables** and add `DATABASE_URL` with that connection string for **Production**. Keep it secret.
3. Keep `ADMIN_USERNAME`, `ADMIN_EMAIL`, and `ADMIN_PASSWORD` set for Production. Use a new, unique admin password.
4. Redeploy. The app creates its schema and admin account in Neon on startup.

The app uses SQLite locally unless `DATABASE_URL` is set. Neon becomes the shared persistent store for user accounts, login sessions, books, profile images, and notifications; existing data in Vercel's temporary SQLite database is not migrated automatically.

## Main paths

- `app/main.py` — API routes, validation, authentication, and admin features.
- `app/db.py` — SQLite/Postgres connections, schema, and starter volumes.
- `app/security.py` — password hashing and session token helpers.
- `static/` — the responsive reader interface and assets.
- `tests/` — focused API and access-control tests.

## Test

```sh
python -m unittest discover -s tests -v
```
