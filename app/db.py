import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class HybridRow(dict[str, Any]):
    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return super().__getitem__(tuple(self.keys())[key])
        return super().__getitem__(key)


def postgres_row_factory(cursor: Any) -> Any:
    if cursor.description is None:
        return tuple
    columns = [column.name for column in cursor.description]

    def make_row(values: tuple[Any, ...]) -> HybridRow:
        return HybridRow(zip(columns, values))

    return make_row


class PostgresConnection:
    def __init__(self, connection: Any) -> None:
        self.connection = connection

    def execute(self, query: str, parameters: tuple[Any, ...] = ()) -> Any:
        query = query.replace("strftime('%Y-%m-%d %H:%M:%f', 'now')", "to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS.MS')")
        query = query.replace("datetime('now','-7 days')", "to_char(CURRENT_TIMESTAMP - interval '7 days', 'YYYY-MM-DD HH24:MI:SS')")
        query = query.replace("datetime('now','-1 day')", "to_char(CURRENT_TIMESTAMP - interval '1 day', 'YYYY-MM-DD HH24:MI:SS')")
        query = query.replace("datetime('now','-30 days')", "to_char(CURRENT_TIMESTAMP - interval '30 days', 'YYYY-MM-DD HH24:MI:SS')")
        query = query.replace("updated_at=CURRENT_TIMESTAMP", "updated_at=to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')")
        query = query.replace("username=? COLLATE NOCASE", "lower(username)=lower(?)")
        query = query.replace("email=? COLLATE NOCASE", "lower(email)=lower(?)")
        query = query.replace("u.username COLLATE NOCASE", "lower(u.username)")
        query = query.replace("?", "%s")
        if query.lstrip().upper().startswith("INSERT OR IGNORE INTO"):
            query = query.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1).rstrip().rstrip(";")
            query += " ON CONFLICT DO NOTHING"
        return self.connection.execute(query, parameters)


def get_database_path() -> Path:
    configured_path = os.getenv("DATABASE_PATH")
    if configured_path:
        return Path(configured_path)
    if os.getenv("VERCEL"):
        return Path("/tmp/cosmic_ink.db")
    return Path("data/cosmic_ink.db")


@contextmanager
def connect() -> Iterator[Any]:
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        import psycopg

        connection = psycopg.connect(
            database_url,
            row_factory=postgres_row_factory,
            autocommit=False,
            prepare_threshold=None,
        )
        try:
            with connection:
                yield PostgresConnection(connection)
        finally:
            connection.close()
        return

    database_path = get_database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize() -> None:
    with connect() as db:
        schema = """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                is_public INTEGER NOT NULL DEFAULT 1,
                avatar TEXT NOT NULL DEFAULT '',
                bio TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now'))
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                cover TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'Poetry',
                is_published INTEGER NOT NULL DEFAULT 1,
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now'))
            );
            CREATE TABLE IF NOT EXISTS pages (
                id INTEGER PRIMARY KEY,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                UNIQUE(book_id, page_number)
            );
            CREATE TABLE IF NOT EXISTS favorites (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
                PRIMARY KEY(user_id, book_id)
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
                read_at TEXT,
                UNIQUE(user_id, book_id)
            );
            CREATE INDEX IF NOT EXISTS notifications_for_user
                ON notifications(user_id, read_at, created_at DESC);
            CREATE TABLE IF NOT EXISTS reading_events (
                id INTEGER PRIMARY KEY,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                read_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now'))
            );
            CREATE TABLE IF NOT EXISTS collection_comments (
                id INTEGER PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                commenter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS book_comments (
                id INTEGER PRIMARY KEY,
                book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                commenter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS book_comments_recent
                ON book_comments(created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS scroll_messages (
                id INTEGER PRIMARY KEY,
                sender_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                sender_username TEXT NOT NULL,
                sender_email TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now')),
                read_at TEXT
            );
            CREATE INDEX IF NOT EXISTS scroll_messages_recent
                ON scroll_messages(created_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS analytics_state (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                reset_at TEXT NOT NULL DEFAULT '0001-01-01 00:00:00'
            );
            INSERT OR IGNORE INTO analytics_state(singleton_id)
                VALUES (1);
            """
        if os.getenv("DATABASE_URL"):
            schema = schema.replace("INTEGER PRIMARY KEY", "BIGSERIAL PRIMARY KEY")
            schema = schema.replace(" COLLATE NOCASE", "")
            schema = schema.replace(
                "DEFAULT CURRENT_TIMESTAMP",
                "DEFAULT to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')",
            )
            schema = schema.replace(
                "DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now'))",
                "DEFAULT to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS.MS')",
            )
            for statement in schema.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower ON users(lower(username))"
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower ON users(lower(email))"
            )
        else:
            db.executescript(schema)


def seed_books() -> None:
    examples = [
        (
            "The Lantern in the Rain",
            "Mira of the Vale",
            "A tender collection for the ones who kept a light burning through the storm.",
            "lantern",
            "Longing",
            "<h2>When the rain came</h2><p>I cupped a little lantern<br>against the weather's hand;<br>the dark was wide as winter,<br>but still, the flame could stand.</p>",
        ),
        (
            "A Map of Quiet Things",
            "Rowan Ashford",
            "Small wonders, gathered like pressed flowers between the pages of a well-loved book.",
            "map",
            "Reflection",
            "<h2>Inventory</h2><p>One blue cup, a window,<br>the hush before the snow;<br>your name, still warm with summer,<br>in places no one knows.</p>",
        ),
        (
            "Where the Wild Roses Sleep",
            "Elowen Wren",
            "A gothic garden of poems about grief, renewal, and the brave work of beginning again.",
            "roses",
            "Gothic",
            "<h2>The garden gate</h2><p>Where the wild roses sleep,<br>the iron remembers rain.<br>I turn the key and enter<br>as someone new again.</p>",
        ),
        (
            "Letters to the Moon",
            "Juniper Vale",
            "Unsent letters and moonlit verses for hearts learning to let go.",
            "moon",
            "Love",
            "<h2>After all</h2><p>I wrote you in the margins<br>of every passing year;<br>the moon kept all my letters<br>and never shed a tear.</p>",
        ),
    ]
    with connect() as db:
        if db.execute("SELECT COUNT(*) FROM books").fetchone()[0]:
            return
        for title, author, description, cover, category, content in examples:
            cursor = db.execute(
                """INSERT INTO books(title, author, description, cover, category)
                   VALUES (?, ?, ?, ?, ?) RETURNING id""",
                (title, author, description, cover, category),
            )
            db.execute(
                "INSERT INTO pages(book_id, page_number, content) VALUES (?, 1, ?)",
                (cursor.fetchone()["id"], content),
            )
