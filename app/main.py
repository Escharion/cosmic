import base64
import binascii
import copy
import html
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security import hash_password, new_session_token, token_digest, verify_password
from app.store import DEFAULT_STATE, StoreConflict, StoreError, get_store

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


@asynccontextmanager
async def lifespan(_: FastAPI):
    startup()
    yield


app = FastAPI(title="Cosmic Ink", version="2.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/assets", StaticFiles(directory=ROOT / "assets"), name="assets")


class SignupInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=1)


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1)


class ProfileInput(BaseModel):
    avatar: str = Field(default="", max_length=1_500_000)
    bio: str = Field(default="", max_length=500)
    collection_name: str | None = Field(default=None, min_length=1, max_length=50)

    @field_validator("collection_name")
    @classmethod
    def clean_collection_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Choose a name for your collection.")
        return value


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
            if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                self.output.append(f'<span style="color:{color}">')
                self.open_tags.append("span")
            return
        if tag == "span":
            style = next((value for name, value in attrs if name == "style"), None) or ""
            color = re.fullmatch(r"\s*color:\s*(#[0-9a-fA-F]{6})\s*;?\s*", style)
            if color:
                self.output.append(f'<span style="color:{color.group(1)}">')
                self.open_tags.append(tag)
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


def now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp() -> str:
    return now().isoformat()


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def identity(username: str) -> str:
    return f"{username}@cosmicink"


def normalize_login(value: str) -> str:
    value = value.strip()
    suffix = "@cosmicink"
    if value.casefold().endswith(suffix):
        return value[: -len(suffix)]
    if "@" in value:
        return ""
    return value


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "username": user["username"],
        "email": user["email"],
        "avatar": user["avatar"],
        "bio": user["bio"],
        "collection_name": user.get("collection_name", "My Collection"),
        "is_admin": bool(user["is_admin"]),
    }


def get_optional_user(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    state = get_store().read()
    session = state["sessions"].get(token_digest(token))
    if not session or parse_time(session["expires_at"]) <= now():
        return None
    return state["users"].get(str(session["user_id"]))


def require_user(request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Please sign in to continue.")
    return user


def require_admin(user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, Any]:
    if not user["is_admin"]:
        raise HTTPException(status_code=403, detail="The scriptorium is for the keeper only.")
    return user


def set_session(response: Response, user_id: int) -> None:
    token = new_session_token()
    expires = (now() + timedelta(days=SESSION_DAYS)).isoformat()
    get_store().update(
        lambda state: state["sessions"].__setitem__(
            token_digest(token),
            {"user_id": user_id, "expires_at": expires, "created_at": timestamp()},
        )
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


def book_record(state: dict[str, Any], book: dict[str, Any], user_id: int | None = None) -> dict[str, Any]:
    reset_at = state["meta"]["analytics_reset_at"]
    likes = sum(
        1
        for key, created_at in state["favorites"].items()
        if key.endswith(f":{book['id']}") and created_at > reset_at
    )
    reads = sum(
        event["book_id"] == book["id"] and event["read_at"] > reset_at
        for event in state["reading_events"]
    )
    return {
        "id": book["id"],
        "title": book["title"],
        "author": "Emmanuel" if book["created_by"] is not None else book["author"],
        "description": book["description"],
        "cover": book["cover"],
        "category": book["category"],
        "is_published": bool(book["is_published"]),
        "likes": likes,
        "reads": reads,
        "is_favorite": bool(user_id is not None and f"{user_id}:{book['id']}" in state["favorites"]),
    }


def next_id(state: dict[str, Any], collection: str) -> int:
    state["meta"]["next_ids"][collection] += 1
    return state["meta"]["next_ids"][collection]


def create_admin_from_environment() -> None:
    username = os.getenv("ADMIN_USERNAME", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")
    if not username and not password:
        return
    if not username or not password:
        raise RuntimeError("Set ADMIN_USERNAME and ADMIN_PASSWORD together.")
    username = normalize_login(username)
    if not re.fullmatch(r"[A-Za-z0-9_]{2,32}", username):
        raise RuntimeError("ADMIN_USERNAME must use 2–32 letters, numbers, or underscores.")
    password_hash = hash_password(password)

    def ensure_admin(state: dict[str, Any]) -> None:
        existing = next(
            (item for item in state["users"].values() if item["username"].casefold() == username.casefold()),
            None,
        )
        if existing:
            if not existing["is_admin"]:
                raise RuntimeError("ADMIN_USERNAME matches an existing non-admin account.")
            return
        user_id = next_id(state, "users")
        state["users"][str(user_id)] = {
            "id": user_id,
            "username": username,
            "email": identity(username),
            "password_hash": password_hash,
            "is_admin": True,
            "is_public": True,
            "avatar": "",
            "bio": "",
            "collection_name": "My Collection",
            "created_at": timestamp(),
        }

    get_store().update(ensure_admin)


def seed_books() -> None:
    examples = [
        ("The Lantern in the Rain", "Mira of the Vale", "A tender collection for the ones who kept a light burning through the storm.", "lantern", "Longing", "<h2>When the rain came</h2><p>I cupped a little lantern<br>against the weather's hand;<br>the dark was wide as winter,<br>but still, the flame could stand.</p>"),
        ("A Map of Quiet Things", "Rowan Ashford", "Small wonders, gathered like pressed flowers between the pages of a well-loved book.", "map", "Reflection", "<h2>Inventory</h2><p>One blue cup, a window,<br>the hush before the snow;<br>your name, still warm with summer,<br>in places no one knows.</p>"),
        ("Where the Wild Roses Sleep", "Elowen Wren", "A gothic garden of poems about grief, renewal, and the brave work of beginning again.", "roses", "Gothic", "<h2>The garden gate</h2><p>Where the wild roses sleep,<br>the iron remembers rain.<br>I turn the key and enter<br>as someone new again.</p>"),
        ("Letters to the Moon", "Juniper Vale", "Unsent letters and moonlit verses for hearts learning to let go.", "moon", "Love", "<h2>After all</h2><p>I wrote you in the margins<br>of every passing year;<br>the moon kept all my letters<br>and never shed a tear.</p>"),
    ]

    def seed(state: dict[str, Any]) -> None:
        if state["books"]:
            return
        for title, author, description, cover, category, content in examples:
            book_id = next_id(state, "books")
            created_at = timestamp()
            state["books"][str(book_id)] = {
                "id": book_id,
                "title": title,
                "author": author,
                "description": description,
                "cover": cover,
                "category": category,
                "is_published": True,
                "created_by": None,
                "created_at": created_at,
                "updated_at": created_at,
                "pages": [content],
            }

    get_store().update(seed)


def startup() -> None:
    store = get_store()
    store.check()
    get_store().update(lambda state: None)
    create_admin_from_environment()
    seed_books()


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    get_store().check()
    return {"status": "ok", "service": "Cosmic Ink"}


@app.post("/api/auth/signup", status_code=201)
def signup(payload: SignupInput, response: Response) -> dict[str, Any]:
    username = payload.username
    if not re.fullmatch(r"[A-Za-z0-9_]{2,32}", username):
        raise HTTPException(status_code=422, detail="Choose 2–32 letters, numbers, or underscores.")
    if username.casefold() == normalize_login(os.getenv("ADMIN_USERNAME", "ESCHARION")).casefold():
        raise HTTPException(status_code=409, detail="That name is reserved.")
    password_hash = hash_password(payload.password)
    created_at = timestamp()

    def create_user(state: dict[str, Any]) -> dict[str, Any]:
        if any(user["username"].casefold() == username.casefold() for user in state["users"].values()):
            raise HTTPException(status_code=409, detail="That Cosmic Ink name is already in use.")
        user_id = next_id(state, "users")
        user = {
            "id": user_id,
            "username": username,
            "email": identity(username),
            "password_hash": password_hash,
            "is_admin": False,
            "is_public": True,
            "avatar": "",
            "bio": "",
            "collection_name": "My Collection",
            "created_at": created_at,
        }
        state["users"][str(user_id)] = user
        return user

    user = get_store().update(create_user)
    set_session(response, user["id"])
    return {"user": public_user(user)}


@app.post("/api/auth/login")
def login(payload: LoginInput, response: Response) -> dict[str, Any]:
    username = normalize_login(payload.username)
    state = get_store().read()
    user = next(
        (item for item in state["users"].values() if item["username"].casefold() == username.casefold()),
        None,
    )
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="The Cosmic Ink name or password was not recognised.")
    set_session(response, user["id"])
    return {"user": public_user(user)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        key = token_digest(token)
        get_store().update(lambda state: state["sessions"].pop(key, None))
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
            "is_public": bool(user["is_public"]),
            "created_at": user["created_at"],
        }
    }


@app.delete("/api/account")
def delete_account(
    payload: DeleteAccountInput,
    response: Response,
    user: Annotated[dict[str, Any], Depends(require_user)],
) -> dict[str, bool]:
    if user["is_admin"]:
        raise HTTPException(status_code=403, detail="The Keeper account cannot be deleted from account settings.")
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="The password was not recognised.")

    def remove_user(state: dict[str, Any]) -> None:
        user_id = user["id"]
        state["users"].pop(str(user_id), None)
        state["sessions"] = {
            key: value for key, value in state["sessions"].items() if value["user_id"] != user_id
        }
        state["favorites"] = {
            key: value for key, value in state["favorites"].items() if not key.startswith(f"{user_id}:")
        }
        state["notifications"] = {
            key: value for key, value in state["notifications"].items() if value["user_id"] != user_id
        }
        for event in state["reading_events"]:
            if event["user_id"] == user_id:
                event["user_id"] = None
        for scroll in state["scroll_messages"].values():
            if scroll["sender_id"] == user_id:
                scroll["sender_id"] = None

    get_store().update(remove_user)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


@app.put("/api/profile")
def update_profile(payload: ProfileInput, user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, Any]:
    avatar = validate_avatar(payload.avatar)

    def update(state: dict[str, Any]) -> dict[str, Any]:
        target = state["users"][str(user["id"])]
        target["avatar"] = avatar
        target["bio"] = payload.bio.strip()
        if payload.collection_name is not None:
            target["collection_name"] = payload.collection_name
        return copy.deepcopy(target)

    updated = get_store().update(update)
    return {"user": public_user(updated)}


@app.get("/api/books")
def list_books(
    request: Request,
    q: str = "",
    sort: str = "popular",
    category: str = "",
) -> dict[str, Any]:
    user = get_optional_user(request)
    state = get_store().read()
    query = q.casefold()
    books = [
        book
        for book in state["books"].values()
        if book["is_published"]
        and (not query or query in " ".join((book["title"], book["author"], book["description"])).casefold())
        and (not category or book["category"] == category)
    ]
    records = [book_record(state, book, user["id"] if user else None) for book in books]
    if sort == "new":
        records.sort(key=lambda item: next(book["created_at"] for book in books if book["id"] == item["id"]), reverse=True)
    elif sort == "read":
        records.sort(key=lambda item: (item["reads"], item["id"]), reverse=True)
    else:
        records.sort(key=lambda item: (item["likes"], item["id"]), reverse=True)
    return {"books": records}


@app.get("/api/books/{book_id}")
def get_book(book_id: int, request: Request) -> dict[str, Any]:
    user = get_optional_user(request)

    def record_read(state: dict[str, Any]) -> dict[str, Any]:
        book = state["books"].get(str(book_id))
        if not book or (not book["is_published"] and (not user or not user["is_admin"])):
            raise HTTPException(status_code=404, detail="This volume is not in the public archives.")
        state["reading_events"].append(
            {"user_id": user["id"] if user else None, "book_id": book_id, "read_at": timestamp()}
        )
        result = book_record(state, book, user["id"] if user else None)
        result["pages"] = [
            {"number": number, "content": content} for number, content in enumerate(book["pages"], start=1)
        ]
        return result

    return {"book": get_store().update(record_read)}


@app.post("/api/books/{book_id}/favorite")
def toggle_favorite(book_id: int, user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, bool]:
    key = f"{user['id']}:{book_id}"

    def toggle(state: dict[str, Any]) -> bool:
        book = state["books"].get(str(book_id))
        if not book or not book["is_published"]:
            raise HTTPException(status_code=404, detail="This volume is not in the public archives.")
        if key in state["favorites"]:
            del state["favorites"][key]
            return False
        state["favorites"][key] = timestamp()
        return True

    return {"favorited": get_store().update(toggle)}


@app.get("/api/collection")
def my_collection(user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, Any]:
    state = get_store().read()
    saved = [
        (key, created_at)
        for key, created_at in state["favorites"].items()
        if key.startswith(f"{user['id']}:")
    ]
    saved.sort(key=lambda item: item[1], reverse=True)
    books = [
        book_record(state, state["books"][key.split(":")[1]], user["id"])
        for key, _ in saved
        if key.split(":")[1] in state["books"]
    ]
    return {"is_public": bool(user["is_public"]), "books": books}


@app.get("/api/notifications")
def notifications(user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, Any]:
    state = get_store().read()
    rows = []
    for notice in state["notifications"].values():
        book = state["books"].get(str(notice["book_id"]))
        if notice["user_id"] == user["id"] and book:
            rows.append(
                {
                    "id": notice["id"],
                    "book_id": notice["book_id"],
                    "title": book["title"],
                    "author": book["author"],
                    "created_at": notice["created_at"],
                    "read_at": notice["read_at"],
                }
            )
    rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    return {"notifications": rows, "unread_count": sum(row["read_at"] is None for row in rows)}


@app.post("/api/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int, user: Annotated[dict[str, Any], Depends(require_user)]
) -> dict[str, bool]:
    def mark(state: dict[str, Any]) -> bool:
        notice = state["notifications"].get(str(notification_id))
        if not notice or notice["user_id"] != user["id"]:
            return False
        notice["read_at"] = notice["read_at"] or timestamp()
        return True

    if not get_store().update(mark):
        raise HTTPException(status_code=404, detail="This notification could not be found.")
    return {"ok": True}


@app.put("/api/collection/privacy")
def collection_privacy(
    payload: PrivacyInput, user: Annotated[dict[str, Any], Depends(require_user)]
) -> dict[str, bool]:
    get_store().update(
        lambda state: state["users"][str(user["id"])].__setitem__("is_public", payload.is_public)
    )
    return {"is_public": payload.is_public}


@app.get("/api/collections")
def public_collections(request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    state = get_store().read()
    owners = [owner for owner in state["users"].values() if owner["is_public"]]
    owners.sort(
        key=lambda owner: (
            -sum(key.startswith(f"{owner['id']}:") for key in state["favorites"]),
            owner["username"].casefold(),
        )
    )
    collections = []
    for owner in owners:
        saved = [
            (key, created_at)
            for key, created_at in state["favorites"].items()
            if key.startswith(f"{owner['id']}:")
        ]
        saved.sort(key=lambda item: item[1], reverse=True)
        books = [
            book_record(state, state["books"][key.split(":")[1]], user["id"] if user else None)
            for key, _ in saved
            if key.split(":")[1] in state["books"]
            and state["books"][key.split(":")[1]]["is_published"]
        ]
        collections.append(
            {
                "owner": {
                    "id": owner["id"],
                    "username": owner["username"],
                    "avatar": owner["avatar"],
                    "bio": owner["bio"],
                    "collection_name": owner.get("collection_name", "My Collection"),
                    "book_count": len(books),
                },
                "books": books,
            }
        )
    return {"collections": collections}


@app.get("/api/collections/{username}")
def get_collection(username: str, request: Request) -> dict[str, Any]:
    user = get_optional_user(request)
    state = get_store().read()
    owner = next(
        (item for item in state["users"].values() if item["username"].casefold() == username.casefold()),
        None,
    )
    if not owner or (not owner["is_public"] and (not user or user["id"] != owner["id"])):
        raise HTTPException(status_code=404, detail="This collection is not in the public archives.")
    saved = [
        (key, created_at)
        for key, created_at in state["favorites"].items()
        if key.startswith(f"{owner['id']}:")
    ]
    saved.sort(key=lambda item: item[1], reverse=True)
    books = [
        book_record(state, state["books"][key.split(":")[1]], user["id"] if user else None)
        for key, _ in saved
        if key.split(":")[1] in state["books"]
        and state["books"][key.split(":")[1]]["is_published"]
    ]
    return {"owner": public_user(owner), "books": books}


@app.post("/api/scrolls", status_code=201)
def send_scroll(payload: ScrollInput, user: Annotated[dict[str, Any], Depends(require_user)]) -> dict[str, Any]:
    created_at = timestamp()

    def create(state: dict[str, Any]) -> int:
        scroll_id = next_id(state, "scroll_messages")
        state["scroll_messages"][str(scroll_id)] = {
            "id": scroll_id,
            "sender_id": user["id"],
            "sender_username": user["username"],
            "sender_email": user["email"],
            "subject": payload.subject,
            "body": payload.body,
            "created_at": created_at,
            "read_at": None,
        }
        return scroll_id

    return {"ok": True, "id": get_store().update(create)}


@app.get("/api/admin/scrolls")
def admin_scrolls(_: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, Any]:
    state = get_store().read()
    rows = sorted(
        state["scroll_messages"].values(),
        key=lambda item: (item["created_at"], item["id"]),
        reverse=True,
    )
    return {"total": len(rows), "scrolls": rows[:100]}


@app.get("/api/admin/scrolls/{scroll_id}")
def read_admin_scroll(
    scroll_id: int,
    _: Annotated[dict[str, Any], Depends(require_admin)],
) -> dict[str, Any]:
    def mark_read(state: dict[str, Any]) -> dict[str, Any] | None:
        row = state["scroll_messages"].get(str(scroll_id))
        if row:
            row["read_at"] = row["read_at"] or timestamp()
            return copy.deepcopy(row)
        return None

    row = get_store().update(mark_read)
    if row is None:
        raise HTTPException(status_code=404, detail="This scroll could not be found.")
    return {"scroll": row}


@app.get("/api/admin/analytics")
def analytics(_: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, Any]:
    state = get_store().read()
    reset_at = state["meta"]["analytics_reset_at"]
    current = now()
    users = [user for user in state["users"].values() if user["created_at"] > reset_at]
    books = [book for book in state["books"].values() if book["created_at"] > reset_at]
    events = [event for event in state["reading_events"] if event["read_at"] > reset_at]
    saves = {key: value for key, value in state["favorites"].items() if value > reset_at}
    scrolls = [item for item in state["scroll_messages"].values() if item["created_at"] > reset_at]
    recent_reads = [event for event in events if parse_time(event["read_at"]) >= current - timedelta(days=1)]
    weekly_reads = [event for event in events if parse_time(event["read_at"]) >= current - timedelta(days=7)]
    monthly_reads = [event for event in events if parse_time(event["read_at"]) >= current - timedelta(days=30)]
    per_book: dict[int, dict[str, Any]] = {}
    for book in state["books"].values():
        likes = sum(key.endswith(f":{book['id']}") for key in saves)
        reads = sum(event["book_id"] == book["id"] for event in events)
        per_book[book["id"]] = {
            "id": book["id"],
            "title": book["title"],
            "author": "Emmanuel" if book["created_by"] is not None else book["author"],
            "likes": likes,
            "reads": reads,
        }
    ranked = [item for item in per_book.values() if item["likes"] or item["reads"]]
    most_liked = sorted(ranked, key=lambda item: (item["likes"], item["reads"]), reverse=True)[:5]
    most_read = sorted(ranked, key=lambda item: (item["reads"], item["likes"]), reverse=True)[:5]
    saved_per_user = [
        sum(key.startswith(f"{user['id']}:") for key in saves) for user in users
    ]
    reads_per_book = [
        sum(event["book_id"] == book["id"] for event in events)
        for book in books
    ]
    count_values = {
        "users": len(users),
        "new_users": sum(parse_time(user["created_at"]) >= current - timedelta(days=7) for user in users),
        "active_users": len({event["user_id"] for event in recent_reads if event["user_id"] is not None}),
        "weekly_active_users": len({event["user_id"] for event in weekly_reads if event["user_id"] is not None}),
        "monthly_active_users": len({event["user_id"] for event in monthly_reads if event["user_id"] is not None}),
        "books": sum(book["is_published"] for book in books),
        "drafts": sum(not book["is_published"] for book in books),
        "saved": len(saves),
        "reads": len(events),
        "public_collections": sum(user["is_public"] for user in users),
        "received_scrolls": len(scrolls),
        "unread_scrolls": sum(item["read_at"] is None for item in scrolls),
        "avg_saved_per_user": round(sum(saved_per_user) / len(saved_per_user), 1) if saved_per_user else None,
        "avg_reads_per_book": round(sum(reads_per_book) / len(reads_per_book), 1) if reads_per_book else None,
    }
    recent_users = sorted(users, key=lambda item: item["created_at"], reverse=True)[:8]
    activity = []
    today = current.date()
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        activity.append(
            {
                "day": day.isoformat(),
                "reads": sum(parse_time(item["read_at"]).date() == day for item in events),
                "saves": sum(parse_time(item).date() == day for item in saves.values()),
                "signups": sum(parse_time(item["created_at"]).date() == day for item in users),
            }
        )
    category_counts: dict[str, dict[str, int]] = {}
    for book in books:
        if not book["is_published"]:
            continue
        item = category_counts.setdefault(book["category"], {"category": book["category"], "books": 0, "saves": 0})
        item["books"] += 1
        item["saves"] += sum(
            key.endswith(f":{book['id']}") and parse_time(saved_at) > parse_time(reset_at)
            for key, saved_at in state["favorites"].items()
        )
    categories = sorted(category_counts.values(), key=lambda item: (item["books"], item["saves"]), reverse=True)[:8]
    return {
        "counts": count_values,
        "most_liked": most_liked,
        "most_read": most_read,
        "recent_users": [
            {"username": user["username"], "email": user["email"], "created_at": user["created_at"]}
            for user in recent_users
        ],
        "activity": activity,
        "categories": categories,
    }


@app.post("/api/admin/analytics/reset")
def reset_analytics(_: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, bool | str]:
    reset_at = timestamp()
    get_store().update(lambda state: state["meta"].__setitem__("analytics_reset_at", reset_at))
    return {"ok": True, "reset_at": reset_at}


@app.get("/api/admin/books")
def admin_books(_: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, Any]:
    state = get_store().read()
    rows = sorted(state["books"].values(), key=lambda item: (item["updated_at"], item["id"]), reverse=True)
    items = [
        {**book_record(state, row), "pages": row["pages"] or [""]}
        for row in rows
    ]
    return {"books": items}


def notify_users(state: dict[str, Any], book_id: int, created_at: str) -> None:
    for user in state["users"].values():
        notice_id = next_id(state, "notifications")
        state["notifications"][str(notice_id)] = {
            "id": notice_id,
            "user_id": user["id"],
            "book_id": book_id,
            "created_at": created_at,
            "read_at": None,
        }


@app.post("/api/admin/books", status_code=201)
def create_book(payload: BookInput, user: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, Any]:
    created_at = timestamp()

    def create(state: dict[str, Any]) -> dict[str, Any]:
        book_id = next_id(state, "books")
        book = {
            "id": book_id,
            "title": payload.title.strip(),
            "author": user["username"],
            "description": payload.description.strip(),
            "cover": payload.cover.strip() or "lantern",
            "category": payload.category.strip() or "Poetry",
            "is_published": payload.is_published,
            "created_by": user["id"],
            "created_at": created_at,
            "updated_at": created_at,
            "pages": [sanitize_html(content) for content in payload.pages],
        }
        state["books"][str(book_id)] = book
        if book["is_published"]:
            notify_users(state, book_id, created_at)
        return {**book_record(state, book), "pages": book["pages"]}

    return {"book": get_store().update(create)}


@app.put("/api/admin/books/{book_id}")
def update_book(
    book_id: int, payload: BookInput, _: Annotated[dict[str, Any], Depends(require_admin)]
) -> dict[str, Any]:
    updated_at = timestamp()

    def update(state: dict[str, Any]) -> dict[str, Any] | None:
        book = state["books"].get(str(book_id))
        if not book:
            return None
        was_published = book["is_published"]
        book.update(
            {
                "title": payload.title.strip(),
                "description": payload.description.strip(),
                "cover": payload.cover.strip() or "lantern",
                "category": payload.category.strip() or "Poetry",
                "is_published": payload.is_published,
                "updated_at": updated_at,
                "pages": [sanitize_html(content) for content in payload.pages],
            }
        )
        if payload.is_published and not was_published:
            notify_users(state, book_id, updated_at)
        return {**book_record(state, book), "pages": book["pages"]}

    book = get_store().update(update)
    if book is None:
        raise HTTPException(status_code=404, detail="This volume could not be found.")
    return {"book": book}


@app.delete("/api/admin/books/{book_id}")
def delete_book(book_id: int, _: Annotated[dict[str, Any], Depends(require_admin)]) -> dict[str, bool]:
    def remove(state: dict[str, Any]) -> bool:
        if state["books"].pop(str(book_id), None) is None:
            return False
        state["favorites"] = {
            key: value for key, value in state["favorites"].items() if not key.endswith(f":{book_id}")
        }
        state["notifications"] = {
            key: value for key, value in state["notifications"].items() if value["book_id"] != book_id
        }
        state["reading_events"] = [
            event for event in state["reading_events"] if event["book_id"] != book_id
        ]
        return True

    if not get_store().update(remove):
        raise HTTPException(status_code=404, detail="This volume could not be found.")
    return {"ok": True}
