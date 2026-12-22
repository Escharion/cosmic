import base64
import binascii
import html
import os
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db import connect, initialize, seed_books
from app.security import hash_password, new_session_token, token_digest, verify_password

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
SESSION_COOKIE = "cosmic_ink_session"
SESSION_DAYS = 30


def load_local_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_local_env()

app = FastAPI(title="Cosmic Ink", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class SignupInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    username: str = Field(min_length=2, max_length=32)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1)


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1)


class ProfileInput(BaseModel):
    avatar: str = Field(default="", max_length=1_500_000)
    bio: str = Field(default="", max_length=500)


class DeleteAccountInput(BaseModel):
    password: str = Field(min_length=1)


class PrivacyInput(BaseModel):
    is_public: bool


class ScrollInput(BaseModel):
    subject: str = Field(default="", max_length=120)
    body: str = Field(min_length=1, max_length=5000)

    @field_validator("subject")
    @classmethod
    def clean_subject(cls, value: str) -> str:
        return value.strip()

    @field_validator("body")
    @classmethod
    def clean_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Write a message before sending your scroll.")
        return value


class BookInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=3000)
    cover: str = Field(default="lantern", max_length=1_400_000)
    category: str = Field(default="Poetry", max_length=60)
    is_published: bool = True
    pages: list[str] = Field(min_length=1, max_length=100)

    @field_validator("cover")
    @classmethod
    def validate_cover(cls, value: str) -> str:
        if value in {"lantern", "moon", "roses", "map"}:
            return value
        if value.startswith("data:image/"):
            match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value)
            if not match:
                raise ValueError("Use a PNG, JPEG, or WebP cover image.")
            try:
                image_size = len(base64.b64decode(match.group(2), validate=True))
            except binascii.Error as exc:
                raise ValueError("The cover image data is invalid.") from exc
            if image_size > 1_000_000:
                raise ValueError("Cover images must be under 1 MB.")
            return value
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or len(value) > 2000
            or any(char.isspace() or char in "\"'<>\\(){};" for char in value)
        ):
            raise ValueError("Cover must use a built-in style or a safe HTTPS image URL.")
        return value


class AllowedHTML(HTMLParser):
    allowed = {"p", "br", "h1", "h2", "h3", "strong", "em", "b", "i", "u", "blockquote", "ul", "ol", "li"}
    void = {"br"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.output: list[str] = []
        self.open_tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "div":
            tag = "p"
        if tag == "font":
            color = next((value for name, value in attrs if name == "color"), None)
            tag = "span"
            if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                self.output.append(f'<span style="color:{color}">')
                self.open_tags.append(tag)
                return
            return
        if tag == "span":
            style = next((value for name, value in attrs if name == "style"), None) or ""
            color = re.fullmatch(r"\s*color:\s*(#[0-9a-fA-F]{6})\s*;?\s*", style)
            if color:
                self.output.append(f'<span style="color:{color.group(1)}">')
                self.open_tags.append(tag)
                return
            return
        if tag in self.allowed:
            self.output.append(f"<{tag}>")
            if tag not in self.void:
                self.open_tags.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div":
            tag = "p"
        if tag == "font":
            tag = "span"
        if tag in self.open_tags:
            while self.open_tags:
                opened = self.open_tags.pop()
                self.output.append(f"</{opened}>")
                if opened == tag:
                    break

    def handle_data(self, data: str) -> None:
        self.output.append(html.escape(data))

    def result(self) -> str:
        while self.open_tags:
            self.output.append(f"</{self.open_tags.pop()}>")
        return "".join(self.output)


def sanitize_html(value: str) -> str:
    parser = AllowedHTML()
    parser.feed(value)
    parser.close()
    return parser.result()


def public_user(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "avatar": row["avatar"],
        "bio": row["bio"],
        "is_admin": bool(row["is_admin"]),
    }


def get_optional_user(request: Request) -> Any | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        row = db.execute(
            """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.expires_at>?""",
            (token_digest(token), now),
        ).fetchone()
    return row


def require_user(request: Request) -> Any:
    user = get_optional_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Please sign in to continue.")
    return user


def require_admin(user: Annotated[Any, Depends(require_user)]) -> Any:
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="The scriptorium is for the keeper only.")
    return user


def set_session(response: Response, user_id: int) -> None:
    token = new_session_token()
    expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    with connect() as db:
        db.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_digest(token), user_id, expires.isoformat()),
        )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        samesite="lax",
        max_age=SESSION_DAYS * 24 * 60 * 60,
        path="/",
    )


def validate_avatar(value: str) -> str:
    if not value:
        return ""
    if value.startswith("data:image/"):
        match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value)
        if not match:
            raise HTTPException(status_code=400, detail="Use a PNG, JPEG, or WebP profile image.")
        try:
            image_size = len(base64.b64decode(match.group(2), validate=True))
        except binascii.Error as exc:
            raise HTTPException(status_code=400, detail="The profile image data is invalid.") from exc
        if image_size > 1_000_000:
            raise HTTPException(status_code=413, detail="Profile images must be under 1 MB.")
        return value
    if not value.startswith("https://") or len(value) > 2000:
        raise HTTPException(status_code=400, detail="Profile image must be an HTTPS URL or image upload.")
    return value


def book_record(db: Any, row: Any, user_id: int | None = None) -> dict[str, Any]:
    stats = db.execute(
        """SELECT (SELECT COUNT(*) FROM favorites
                    WHERE book_id=? AND created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS likes,
                  (SELECT COUNT(*) FROM reading_events
                    WHERE book_id=? AND read_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS reads,
                  EXISTS(SELECT 1 FROM favorites WHERE book_id=? AND user_id=?) AS is_favorite""",
        (row["id"], row["id"], row["id"], user_id or -1),
    ).fetchone()
    return {
        "id": row["id"],
        "title": row["title"],
        "author": "Emmanuel" if row["created_by"] is not None else row["author"],
        "description": row["description"],
        "cover": row["cover"],
        "category": row["category"],
        "is_published": bool(row["is_published"]),
        "likes": stats["likes"],
        "reads": stats["reads"],
        "is_favorite": bool(stats["is_favorite"]),
    }


def create_admin_from_environment() -> None:
    username = os.getenv("ADMIN_USERNAME", "").strip()
    email = os.getenv("ADMIN_EMAIL", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")
    if not any((username, email, password)):
        return
    if not all((username, email, password)):
        raise RuntimeError("Set ADMIN_USERNAME, ADMIN_EMAIL, and ADMIN_PASSWORD together.")
    with connect() as db:
        existing = db.execute(
            "SELECT id, is_admin FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?)",
            (username, email),
        ).fetchone()
        if existing:
            if not existing["is_admin"]:
                raise RuntimeError("Admin configuration matches an existing non-admin account.")
            return
        db.execute(
            """INSERT INTO users(username, email, password_hash, is_admin)
               VALUES (?, ?, ?, 1)""",
            (username, email, hash_password(password)),
        )


@app.on_event("startup")
def startup() -> None:
    initialize()
    create_admin_from_environment()
    seed_books()


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "Cosmic Ink"}


@app.post("/api/auth/signup", status_code=201)
def signup(payload: SignupInput, response: Response) -> dict[str, Any]:
    if not re.fullmatch(r"[\w.-]+@[\w.-]+\.[A-Za-z]{2,}", payload.email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    if not re.fullmatch(r"[A-Za-z0-9_]{2,32}", payload.username):
        raise HTTPException(status_code=422, detail="Username must use 2–32 letters, numbers, or underscores.")
    with connect() as db:
        if payload.username.casefold() == os.getenv("ADMIN_USERNAME", "ESCHARION").casefold():
            raise HTTPException(status_code=409, detail="That username is reserved.")
        try:
            cursor = db.execute(
                "INSERT INTO users(username, email, password_hash) VALUES (?, ?, ?) RETURNING id",
                (payload.username, payload.email, hash_password(payload.password)),
            )
        except Exception as exc:
            if (
                "UNIQUE constraint failed" in str(exc)
                or "duplicate key value violates unique constraint" in str(exc)
            ):
                raise HTTPException(status_code=409, detail="That username or email is already in use.") from exc
            raise
        user_id = cursor.fetchone()["id"]
    set_session(response, user_id)
    return {"user": {"id": user_id, "username": payload.username, "avatar": "", "bio": "", "is_admin": False}}


@app.post("/api/auth/login")
def login(payload: LoginInput, response: Response) -> dict[str, Any]:
    with connect() as db:
        user = db.execute("SELECT * FROM users WHERE lower(username)=lower(?)", (payload.username,)).fetchone()
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="The username or password was not recognised.")
    set_session(response, user["id"])
    return {"user": public_user(user)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_digest(token),))
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


@app.get("/api/me")
def me(request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    if user is None:
        return {"user": None}
    return {
        "user": {
            **public_user(user),
            "email": user["email"],
            "is_public": bool(user["is_public"]),
            "created_at": user["created_at"],
        }
    }


@app.delete("/api/account")
def delete_account(
    payload: DeleteAccountInput,
    response: Response,
    user: Annotated[Any, Depends(require_user)],
) -> dict[str, bool]:
    if user["is_admin"]:
        raise HTTPException(status_code=403, detail="The Keeper account cannot be deleted from account settings.")
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="The password was not recognised.")
    with connect() as db:
        db.execute("DELETE FROM users WHERE id=?", (user["id"],))
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


@app.put("/api/profile")
def update_profile(payload: ProfileInput, user: Annotated[Any, Depends(require_user)]) -> dict[str, Any]:
    avatar = validate_avatar(payload.avatar)
    with connect() as db:
        db.execute("UPDATE users SET avatar=?, bio=? WHERE id=?", (avatar, payload.bio.strip(), user["id"]))
        updated = db.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    return {"user": public_user(updated)}


@app.get("/api/books")
def list_books(
    request: Request,
    q: str = "",
    sort: str = "popular",
    category: str = "",
) -> dict[str, Any]:
    user = get_optional_user(request)
    order = {
        "popular": "likes DESC, b.created_at DESC",
        "read": "reads DESC, b.created_at DESC",
        "new": "b.created_at DESC",
    }.get(sort, "likes DESC, b.created_at DESC")
    with connect() as db:
        rows = db.execute(
            f"""SELECT b.*,
                (SELECT COUNT(*) FROM favorites WHERE book_id=b.id) AS likes,
                (SELECT COUNT(*) FROM reading_events WHERE book_id=b.id) AS reads
                FROM books b WHERE b.is_published=1
                AND (?='' OR b.title LIKE ? OR b.author LIKE ? OR b.description LIKE ?)
                AND (?='' OR b.category=?)
                ORDER BY {order}""",
            (q, f"%{q}%", f"%{q}%", f"%{q}%", category, category),
        ).fetchall()
        items = [book_record(db, row, user["id"] if user else None) for row in rows]
    return {"books": items}


@app.get("/api/books/{book_id}")
def get_book(book_id: int, request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    with connect() as db:
        row = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        if not row or (not row["is_published"] and (not user or not user["is_admin"])):
            raise HTTPException(status_code=404, detail="This volume is not in the public archives.")
        db.execute("INSERT INTO reading_events(user_id, book_id) VALUES (?, ?)", (user["id"] if user else None, book_id))
        pages = db.execute(
            "SELECT page_number, content FROM pages WHERE book_id=? ORDER BY page_number", (book_id,)
        ).fetchall()
        result = book_record(db, row, user["id"] if user else None)
    result["pages"] = [{"number": p["page_number"], "content": p["content"]} for p in pages]
    return {"book": result}


@app.post("/api/books/{book_id}/favorite")
def toggle_favorite(book_id: int, user: Annotated[Any, Depends(require_user)]) -> dict[str, bool]:
    with connect() as db:
        if not db.execute("SELECT 1 FROM books WHERE id=? AND is_published=1", (book_id,)).fetchone():
            raise HTTPException(status_code=404, detail="This volume is not in the public archives.")
        existing = db.execute(
            "SELECT 1 FROM favorites WHERE user_id=? AND book_id=?", (user["id"], book_id)
        ).fetchone()
        if existing:
            db.execute("DELETE FROM favorites WHERE user_id=? AND book_id=?", (user["id"], book_id))
            return {"favorited": False}
        db.execute("INSERT INTO favorites(user_id, book_id) VALUES (?, ?)", (user["id"], book_id))
    return {"favorited": True}


@app.get("/api/collection")
def my_collection(user: Annotated[Any, Depends(require_user)]) -> dict[str, Any]:
    with connect() as db:
        row = db.execute("SELECT is_public FROM users WHERE id=?", (user["id"],)).fetchone()
        books = db.execute(
            "SELECT b.* FROM books b JOIN favorites f ON f.book_id=b.id WHERE f.user_id=? ORDER BY f.created_at DESC",
            (user["id"],),
        ).fetchall()
        return {
            "is_public": bool(row["is_public"]),
            "books": [book_record(db, book, user["id"]) for book in books],
        }


@app.get("/api/notifications")
def notifications(user: Annotated[Any, Depends(require_user)]) -> dict[str, Any]:
    with connect() as db:
        rows = db.execute(
            """SELECT n.id, n.book_id, b.title, b.author, n.created_at, n.read_at
               FROM notifications n JOIN books b ON b.id=n.book_id
               WHERE n.user_id=? ORDER BY n.created_at DESC, n.id DESC""",
            (user["id"],),
        ).fetchall()
        unread_count = sum(row["read_at"] is None for row in rows)
    return {
        "notifications": [dict(row) for row in rows],
        "unread_count": unread_count,
    }


@app.post("/api/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int, user: Annotated[Any, Depends(require_user)]
) -> dict[str, bool]:
    with connect() as db:
        cursor = db.execute(
            """UPDATE notifications
               SET read_at=COALESCE(read_at, strftime('%Y-%m-%d %H:%M:%f', 'now'))
               WHERE id=? AND user_id=?""",
            (notification_id, user["id"]),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="This notification could not be found.")
    return {"ok": True}


@app.put("/api/collection/privacy")
def collection_privacy(
    payload: PrivacyInput, user: Annotated[Any, Depends(require_user)]
) -> dict[str, bool]:
    with connect() as db:
        db.execute("UPDATE users SET is_public=? WHERE id=?", (int(payload.is_public), user["id"]))
    return {"is_public": payload.is_public}


@app.get("/api/collections")
def public_collections(request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    with connect() as db:
        owners = db.execute(
            """SELECT u.id, u.username, u.avatar, u.bio, COUNT(f.book_id) AS book_count
               FROM users u LEFT JOIN favorites f ON f.user_id=u.id
               WHERE u.is_public=1 GROUP BY u.id ORDER BY book_count DESC, u.username COLLATE NOCASE"""
        ).fetchall()
        collections = []
        for owner in owners:
            books = db.execute(
                "SELECT b.* FROM books b JOIN favorites f ON f.book_id=b.id WHERE f.user_id=? AND b.is_published=1",
                (owner["id"],),
            ).fetchall()
            collections.append(
                {
                    "owner": dict(owner),
                    "books": [book_record(db, book, user["id"] if user else None) for book in books],
                }
            )
    return {"collections": collections}


@app.get("/api/collections/{username}")
def get_collection(username: str, request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    with connect() as db:
        owner = db.execute(
            "SELECT * FROM users WHERE lower(username)=lower(?)",
            (username,),
        ).fetchone()
        if not owner or (not owner["is_public"] and (not user or user["id"] != owner["id"])):
            raise HTTPException(status_code=404, detail="This collection is not in the public archives.")
        books = db.execute(
            """SELECT b.* FROM books b JOIN favorites f ON f.book_id=b.id
               WHERE f.user_id=? AND b.is_published=1 ORDER BY f.created_at DESC""",
            (owner["id"],),
        ).fetchall()
        return {
            "owner": public_user(owner),
            "books": [book_record(db, book, user["id"] if user else None) for book in books],
        }


@app.post("/api/scrolls", status_code=201)
def send_scroll(payload: ScrollInput, user: Annotated[Any, Depends(require_user)]) -> dict[str, Any]:
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO scroll_messages(sender_id, sender_username, sender_email, subject, body)
               VALUES (?, ?, ?, ?, ?) RETURNING id""",
            (user["id"], user["username"], user["email"], payload.subject, payload.body),
        )
        scroll_id = cursor.fetchone()["id"]
    return {"ok": True, "id": scroll_id}


@app.get("/api/admin/scrolls")
def admin_scrolls(_: Annotated[Any, Depends(require_admin)]) -> dict[str, Any]:
    with connect() as db:
        total = db.execute("SELECT COUNT(*) FROM scroll_messages").fetchone()[0]
        rows = db.execute(
            """SELECT id, sender_username, sender_email, subject, body, created_at, read_at
               FROM scroll_messages ORDER BY created_at DESC, id DESC LIMIT 100"""
        ).fetchall()
    return {"total": total, "scrolls": [dict(row) for row in rows]}


@app.get("/api/admin/scrolls/{scroll_id}")
def read_admin_scroll(
    scroll_id: int,
    _: Annotated[Any, Depends(require_admin)],
) -> dict[str, Any]:
    with connect() as db:
        row = db.execute("SELECT * FROM scroll_messages WHERE id=?", (scroll_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="This scroll could not be found.")
        db.execute(
            """UPDATE scroll_messages
               SET read_at=COALESCE(read_at, strftime('%Y-%m-%d %H:%M:%f', 'now'))
               WHERE id=?""",
            (scroll_id,),
        )
        message = dict(row)
        if message["read_at"] is None:
            message["read_at"] = db.execute(
                "SELECT read_at FROM scroll_messages WHERE id=?", (scroll_id,)
            ).fetchone()["read_at"]
    return {"scroll": message}


@app.get("/api/admin/analytics")
def analytics(_: Annotated[Any, Depends(require_admin)]) -> dict[str, Any]:
    with connect() as db:
        counts = db.execute(
            """WITH state AS (SELECT reset_at FROM analytics_state WHERE singleton_id=1)
               SELECT (SELECT COUNT(*) FROM users
                       WHERE created_at > (SELECT reset_at FROM state)) AS users,
                      (SELECT COUNT(*) FROM users
                       WHERE created_at > (SELECT reset_at FROM state)
                         AND created_at >= datetime('now','-7 days')) AS new_users,
                      (SELECT COUNT(DISTINCT user_id) FROM reading_events
                       WHERE user_id IS NOT NULL AND read_at > (SELECT reset_at FROM state)
                         AND read_at >= datetime('now','-1 day')) AS active_users,
                      (SELECT COUNT(DISTINCT user_id) FROM reading_events
                       WHERE user_id IS NOT NULL AND read_at > (SELECT reset_at FROM state)
                         AND read_at >= datetime('now','-7 days')) AS weekly_active_users,
                      (SELECT COUNT(DISTINCT user_id) FROM reading_events
                       WHERE user_id IS NOT NULL AND read_at > (SELECT reset_at FROM state)
                         AND read_at >= datetime('now','-30 days')) AS monthly_active_users,
                      (SELECT COUNT(*) FROM books
                       WHERE is_published=1 AND created_at > (SELECT reset_at FROM state)) AS books,
                      (SELECT COUNT(*) FROM books
                       WHERE is_published=0 AND created_at > (SELECT reset_at FROM state)) AS drafts,
                      (SELECT COUNT(*) FROM favorites
                       WHERE created_at > (SELECT reset_at FROM state)) AS saved,
                      (SELECT COUNT(*) FROM reading_events
                       WHERE read_at > (SELECT reset_at FROM state)) AS reads,
                      (SELECT COUNT(*) FROM users
                       WHERE is_public=1 AND created_at > (SELECT reset_at FROM state)) AS public_collections,
                      (SELECT COUNT(*) FROM scroll_messages
                       WHERE created_at > (SELECT reset_at FROM state)) AS received_scrolls,
                      (SELECT COUNT(*) FROM scroll_messages
                       WHERE read_at IS NULL AND created_at > (SELECT reset_at FROM state)) AS unread_scrolls,
                      (SELECT ROUND(AVG(saved_count), 1) FROM
                       (SELECT COUNT(f.book_id) AS saved_count FROM users u
                        LEFT JOIN favorites f ON f.user_id=u.id
                          AND f.created_at > (SELECT reset_at FROM state)
                        WHERE u.created_at > (SELECT reset_at FROM state) GROUP BY u.id)) AS avg_saved_per_user,
                      (SELECT ROUND(AVG(read_count), 1) FROM
                       (SELECT COUNT(r.id) AS read_count FROM books b
                        LEFT JOIN reading_events r ON r.book_id=b.id
                          AND r.read_at > (SELECT reset_at FROM state)
                        WHERE b.created_at > (SELECT reset_at FROM state) GROUP BY b.id)) AS avg_reads_per_book
               FROM state"""
        ).fetchone()
        most_liked = db.execute(
            """SELECT * FROM (
                   SELECT b.id, b.title, b.author,
                      (SELECT COUNT(*) FROM favorites f WHERE f.book_id=b.id
                       AND f.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS likes,
                      (SELECT COUNT(*) FROM reading_events r WHERE r.book_id=b.id
                       AND r.read_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS reads
                   FROM books b
               ) AS ranked WHERE likes > 0 OR reads > 0
               ORDER BY likes DESC, reads DESC LIMIT 5"""
        ).fetchall()
        most_read = db.execute(
            """SELECT * FROM (
                   SELECT b.id, b.title, b.author,
                      (SELECT COUNT(*) FROM favorites f WHERE f.book_id=b.id
                       AND f.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS likes,
                      (SELECT COUNT(*) FROM reading_events r WHERE r.book_id=b.id
                       AND r.read_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS reads
                   FROM books b
               ) AS ranked WHERE likes > 0 OR reads > 0
               ORDER BY reads DESC, likes DESC LIMIT 5"""
        ).fetchall()
        recent = db.execute(
            """SELECT username, email, created_at FROM users
               WHERE created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)
               ORDER BY created_at DESC LIMIT 8"""
        ).fetchall()
        if os.getenv("DATABASE_URL"):
            activity = db.execute(
                """SELECT to_char(days.day, 'YYYY-MM-DD') AS day,
                          (SELECT COUNT(*) FROM reading_events r WHERE r.read_at::date=days.day
                           AND r.read_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS reads,
                          (SELECT COUNT(*) FROM favorites f WHERE f.created_at::date=days.day
                           AND f.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS saves,
                          (SELECT COUNT(*) FROM users u WHERE u.created_at::date=days.day
                           AND u.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS signups
                   FROM generate_series(CURRENT_DATE - interval '6 days', CURRENT_DATE, interval '1 day') AS days(day)
                   ORDER BY days.day"""
            ).fetchall()
        else:
            activity = db.execute(
                """WITH RECURSIVE days(day) AS (
                       SELECT date('now', '-6 days')
                       UNION ALL SELECT date(day, '+1 day') FROM days WHERE day < date('now')
                   )
                   SELECT days.day,
                          (SELECT COUNT(*) FROM reading_events r WHERE date(r.read_at)=days.day
                           AND r.read_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS reads,
                          (SELECT COUNT(*) FROM favorites f WHERE date(f.created_at)=days.day
                           AND f.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS saves,
                          (SELECT COUNT(*) FROM users u WHERE date(u.created_at)=days.day
                           AND u.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS signups
                   FROM days ORDER BY days.day"""
            ).fetchall()
        categories = db.execute(
            """SELECT category, COUNT(*) AS books,
                      (SELECT COUNT(*) FROM favorites f JOIN books saved ON saved.id=f.book_id
                       WHERE saved.category=b.category
                         AND f.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)) AS saves
               FROM books b WHERE is_published=1
                 AND b.created_at > (SELECT reset_at FROM analytics_state WHERE singleton_id=1)
               GROUP BY category
               ORDER BY books DESC, saves DESC LIMIT 8"""
        ).fetchall()
    return {
        "counts": dict(counts),
        "most_liked": [dict(row) for row in most_liked],
        "most_read": [dict(row) for row in most_read],
        "recent_users": [dict(row) for row in recent],
        "activity": [dict(row) for row in activity],
        "categories": [dict(row) for row in categories],
    }


@app.post("/api/admin/analytics/reset")
def reset_analytics(_: Annotated[Any, Depends(require_admin)]) -> dict[str, bool | str]:
    with connect() as db:
        db.execute(
            """UPDATE analytics_state
               SET reset_at=strftime('%Y-%m-%d %H:%M:%f', 'now')
               WHERE singleton_id=1"""
        )
        reset_at = db.execute(
            "SELECT reset_at FROM analytics_state WHERE singleton_id=1"
        ).fetchone()["reset_at"]
    return {"ok": True, "reset_at": reset_at}


@app.get("/api/admin/books")
def admin_books(_: Annotated[Any, Depends(require_admin)]) -> dict[str, Any]:
    with connect() as db:
        rows = db.execute("SELECT * FROM books ORDER BY updated_at DESC").fetchall()
        items = []
        for row in rows:
            pages = db.execute(
                "SELECT content FROM pages WHERE book_id=? ORDER BY page_number", (row["id"],)
            ).fetchall()
            items.append(
                {
                    **book_record(db, row),
                    "pages": [page["content"] for page in pages] or [""],
                }
            )
    return {"books": items}


@app.post("/api/admin/books", status_code=201)
def create_book(payload: BookInput, user: Annotated[Any, Depends(require_admin)]) -> dict[str, Any]:
    with connect() as db:
        cursor = db.execute(
            """INSERT INTO books(title, author, description, cover, category, is_published, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (
                payload.title.strip(),
                user["username"],
                payload.description.strip(),
                payload.cover.strip() or "lantern",
                payload.category.strip() or "Poetry",
                int(payload.is_published),
                user["id"],
            ),
        )
        book_id = cursor.fetchone()["id"]
        for number, content in enumerate(payload.pages, start=1):
            db.execute(
                "INSERT INTO pages(book_id, page_number, content) VALUES (?, ?, ?)",
                (book_id, number, sanitize_html(content)),
            )
        if payload.is_published:
            db.execute(
                """INSERT INTO notifications(user_id, book_id)
                   SELECT id, ? FROM users""",
                (book_id,),
            )
        row = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        result = book_record(db, row)
    return {"book": result}


@app.put("/api/admin/books/{book_id}")
def update_book(
    book_id: int, payload: BookInput, _: Annotated[Any, Depends(require_admin)]
) -> dict[str, Any]:
    with connect() as db:
        existing = db.execute(
            "SELECT is_published FROM books WHERE id=?", (book_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="This volume could not be found.")
        db.execute(
            """UPDATE books SET title=?, description=?, cover=?, category=?, is_published=?,
               updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (
                payload.title.strip(),
                payload.description.strip(),
                payload.cover.strip() or "lantern",
                payload.category.strip() or "Poetry",
                int(payload.is_published),
                book_id,
            ),
        )
        db.execute("DELETE FROM pages WHERE book_id=?", (book_id,))
        for number, content in enumerate(payload.pages, start=1):
            db.execute(
                "INSERT INTO pages(book_id, page_number, content) VALUES (?, ?, ?)",
                (book_id, number, sanitize_html(content)),
            )
        if payload.is_published and not existing["is_published"]:
            db.execute(
                """INSERT INTO notifications(user_id, book_id)
                   SELECT id, ? FROM users""",
                (book_id,),
            )
        row = db.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        result = book_record(db, row)
    return {"book": result}


@app.delete("/api/admin/books/{book_id}")
def delete_book(book_id: int, _: Annotated[Any, Depends(require_admin)]) -> dict[str, bool]:
    with connect() as db:
        cursor = db.execute("DELETE FROM books WHERE id=?", (book_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="This volume could not be found.")
    return {"ok": True}
