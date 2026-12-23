import os
import sqlite3
import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.store import DEFAULT_STATE, get_store


ROOT = Path(__file__).resolve().parent.parent
TABLES = (
    "users",
    "sessions",
    "books",
    "pages",
    "favorites",
    "notifications",
    "reading_events",
    "scroll_messages",
    "analytics_state",
)


def load_local_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def serial_time(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def fetch_legacy_rows() -> dict[str, list[dict[str, Any]]]:
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(database_url, row_factory=dict_row) as connection:
            return {
                table: [dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()]
                for table in TABLES
            }

    database_path = Path(os.getenv("LEGACY_SQLITE_PATH", "data/cosmic_ink.db"))
    if not database_path.exists():
        raise RuntimeError("Set DATABASE_URL or point LEGACY_SQLITE_PATH at the existing database.")
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    try:
        return {
            table: [dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()]
            for table in TABLES
        }
    finally:
        connection.close()


def build_json_state(rows: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    state = copy.deepcopy(DEFAULT_STATE)
    pages: dict[int, list[str]] = {}
    for page in sorted(rows["pages"], key=lambda item: (item["book_id"], item["page_number"])):
        pages.setdefault(int(page["book_id"]), []).append(page["content"])

    for row in rows["users"]:
        user_id = int(row["id"])
        username = str(row["username"])
        state["users"][str(user_id)] = {
            "id": user_id,
            "username": username,
            "email": f"{username}@cosmicink",
            "password_hash": row["password_hash"],
            "is_admin": bool(row["is_admin"]),
            "is_public": bool(row["is_public"]),
            "avatar": row["avatar"],
            "bio": row["bio"],
            "created_at": serial_time(row["created_at"]),
        }

    for row in rows["sessions"]:
        state["sessions"][row["token_hash"]] = {
            "user_id": int(row["user_id"]),
            "expires_at": serial_time(row["expires_at"]),
            "created_at": serial_time(row["created_at"]),
        }

    for row in rows["books"]:
        book_id = int(row["id"])
        state["books"][str(book_id)] = {
            "id": book_id,
            "title": row["title"],
            "author": row["author"],
            "description": row["description"],
            "cover": row["cover"],
            "category": row["category"],
            "is_published": bool(row["is_published"]),
            "created_by": row["created_by"],
            "created_at": serial_time(row["created_at"]),
            "updated_at": serial_time(row["updated_at"]),
            "pages": pages.get(book_id, [""]),
        }

    for row in rows["favorites"]:
        state["favorites"][f"{row['user_id']}:{row['book_id']}"] = serial_time(row["created_at"])

    for row in rows["notifications"]:
        notification_id = int(row["id"])
        state["notifications"][str(notification_id)] = {
            "id": notification_id,
            "user_id": int(row["user_id"]),
            "book_id": int(row["book_id"]),
            "created_at": serial_time(row["created_at"]),
            "read_at": serial_time(row["read_at"]) if row["read_at"] else None,
        }

    for row in rows["reading_events"]:
        state["reading_events"].append(
            {
                "user_id": int(row["user_id"]) if row["user_id"] is not None else None,
                "book_id": int(row["book_id"]),
                "read_at": serial_time(row["read_at"]),
            }
        )

    for row in rows["scroll_messages"]:
        scroll_id = int(row["id"])
        username = row["sender_username"]
        state["scroll_messages"][str(scroll_id)] = {
            "id": scroll_id,
            "sender_id": int(row["sender_id"]) if row["sender_id"] is not None else None,
            "sender_username": username,
            "sender_email": f"{username}@cosmicink",
            "subject": row["subject"],
            "body": row["body"],
            "created_at": serial_time(row["created_at"]),
            "read_at": serial_time(row["read_at"]) if row["read_at"] else None,
        }

    if rows["analytics_state"]:
        state["meta"]["analytics_reset_at"] = serial_time(rows["analytics_state"][0]["reset_at"])
    for collection, table in (
        ("users", "users"),
        ("books", "books"),
        ("notifications", "notifications"),
        ("scroll_messages", "scroll_messages"),
    ):
        state["meta"]["next_ids"][collection] = max(
            (int(row["id"]) for row in rows[table]), default=0
        )
    return state


def main() -> None:
    load_local_env()
    if not os.getenv("DATABASE_URL") and not os.getenv("LEGACY_SQLITE_PATH"):
        raise RuntimeError("Set the old DATABASE_URL or LEGACY_SQLITE_PATH for the one-time import.")
    if os.getenv("DATABASE_URL") and not (
        os.getenv("UPSTASH_REDIS_REST_URL") and os.getenv("UPSTASH_REDIS_REST_TOKEN")
    ):
        raise RuntimeError("Set both Upstash REST credentials before migrating the Neon database.")
    rows = fetch_legacy_rows()
    state = build_json_state(rows)
    get_store().import_initial_state(state)
    print(
        "Migration complete: "
        f"{len(state['users'])} users, {len(state['books'])} books, "
        f"{len(state['favorites'])} saved books, {len(state['notifications'])} notices, "
        f"{len(state['scroll_messages'])} scrolls."
    )


if __name__ == "__main__":
    main()
