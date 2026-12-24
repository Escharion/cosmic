# Cosmic Ink

Cosmic Ink is a candlelit poetry library: readers can discover and read publicly available portrait-format volumes, save favorites to their named collection, choose whether that collection is public, and receive in-app notices when new books are published. Public collections appear in the **Fellowship**, where other readers can browse their saved books and open any published volume. Readers can rename their collection in Account Settings. Readers can also send private messages to the keeper through the **Scroll** tab. Scrolls are tied to the sender's account and are visible only in the admin Scriptorium inbox. Account Settings keeps profile details, collection privacy, sign-out, and account deletion together. Readers can upload a profile image or provide an image URL.

The keeper's Scriptorium includes a portrait manuscript editor with cover preview and image uploads, multi-page writing desk, text-color and inline formatting tools, a published-books list, and a Scroll inbox with unread tracking. Admin analytics include registered readers, recent signups, daily/weekly/monthly active readers, published volumes and drafts, saved books, reads, public collections, received and unread messages, average engagement, seven-day activity, category performance, top-read and top-saved volumes, and recent readers. The configured admin account cannot be deleted from Account Settings.

Administrators can reset analytics from the Scriptorium without deleting accounts, books, saved collections, or received Scroll messages; activity is measured from the reset time onward. Deleting a book permanently removes it and its pages, saved-collection entries, and reading history. The writing desk offers automatic cover designs or custom PNG, JPEG, and WebP cover uploads under 1 MB, as well as HTTPS image URLs. Volumes created in the Scriptorium are credited to Emmanuel.

The application uses a small FastAPI backend, JSON records, and a dependency-light HTML/CSS/JavaScript frontend. Local development writes one JSON database file; Vercel uses durable Upstash Redis REST storage with atomic updates. No SQL database or frontend build step is required.

## Run locally

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Edit `.env` and set a unique `ADMIN_PASSWORD` before starting. The admin account is created on first startup from `ADMIN_USERNAME` and `ADMIN_PASSWORD`. The application never stores the admin password in source code. Readers choose a 2–32 character name and receive an in-app identity such as `phantom@cosmicink`; it is not a real email address and cannot receive email or password-reset messages.

```sh
python -m uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>. The JSON database is created at `data/cosmic_ink.json`; change `JSON_DB_PATH` to choose another location. Four sample poetry volumes are added to an empty library on first start.

## Production notes

- Set `COOKIE_SECURE=true` when serving over HTTPS. Keep `.env`, the JSON database, and backups out of source control.
- Supply `ADMIN_USERNAME`, `ADMIN_PASSWORD`, and the Upstash credentials through the deployment platform's secret manager; do not check credentials into source control.
- Session cookies are HttpOnly, SameSite=Lax, and backed by random, hashed, expiring database tokens.
- Local JSON storage is for development on one process. Production uses Upstash Redis as a durable key-value service, storing separate application documents as JSON and atomically applying concurrent updates.
- Book page markup is restricted to a small formatting allowlist before it is saved. Profile image uploads are limited to 1 MB.
- Readers can permanently delete their own account after confirming their password and typing `DELETE`. This removes their profile, saved collection, and sessions; the admin account is protected. Reading events are retained without their former user association for aggregate analytics.

### Vercel deployment

The repository includes `vercel.json` for routing FastAPI through the Vercel Python runtime. Vercel's filesystem is ephemeral; create an Upstash Redis database (for example through the Vercel Marketplace) and add these Production environment variables:

1. `UPSTASH_REDIS_REST_URL`
2. `UPSTASH_REDIS_REST_TOKEN`
3. `ADMIN_USERNAME`
4. `ADMIN_PASSWORD`
5. `COOKIE_SECURE=true`

Keep `JSON_STORE_PREFIX` at its default (`cosmicink:production`) or set a different prefix if sharing a Redis database. For an existing Neon installation, do not deploy/start the new app until the one-time migration below has completed: startup initializes an empty store, which would prevent the importer from safely writing the existing data. `/api/health` checks the persistent store connection. Do not remove the old Neon `DATABASE_URL` until migration and verification are complete.

### Preserve existing data

The migration reads the existing Neon database (or a local legacy SQLite file) and writes users, password hashes, sessions, books and pages, saved books, notices, reading history, scrolls, and analytics state to an empty Upstash store. Existing real email addresses are replaced with the app's non-deliverable `name@cosmicink` identities. First create the Upstash database, then put the old Neon `DATABASE_URL` and the new Upstash credentials in your local `.env`. Ensure `JSON_STORE_PREFIX` matches the value you will configure in Vercel. Run the migration from a trusted local machine:

```sh
python -m pip install -r requirements-migrate.txt
python -m app.migrate_legacy
```

The importer refuses to overwrite a non-empty JSON store. After migration succeeds, add the same Upstash credentials and prefix to Vercel, deploy the new app, and verify it works before removing the old Neon `DATABASE_URL` or database.

## Main paths

- `app/main.py` — API routes, validation, authentication, and admin features.
- `app/store.py` — local JSON persistence and atomic Upstash JSON-document storage.
- `app/migrate_legacy.py` — one-time Neon/SQLite to JSON-store importer.
- `app/security.py` — password hashing and session token helpers.
- `static/` — the responsive reader interface and assets.
- `tests/` — focused API, identity, persistence, and access-control tests.

## Test

```sh
python -m unittest discover -s tests -v
```
