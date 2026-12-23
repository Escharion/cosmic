import copy
import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable


DOCUMENTS = (
    "meta",
    "users",
    "sessions",
    "books",
    "favorites",
    "notifications",
    "reading_events",
    "scroll_messages",
)

DEFAULT_STATE: dict[str, Any] = {
    "meta": {"next_ids": {"users": 0, "books": 0, "notifications": 0, "scroll_messages": 0}, "analytics_reset_at": "0001-01-01T00:00:00+00:00"},
    "users": {},
    "sessions": {},
    "books": {},
    "favorites": {},
    "notifications": {},
    "reading_events": [],
    "scroll_messages": {},
}

CAS_SCRIPT = """
local version = redis.call('GET', KEYS[1]) or '0'
if version ~= ARGV[1] then return 0 end
for i = 2, #KEYS do
  redis.call('SET', KEYS[i], ARGV[i])
end
redis.call('INCR', KEYS[1])
return 1
"""

_local_lock = threading.RLock()


class StoreError(RuntimeError):
    pass


class StoreConflict(StoreError):
    pass


class JSONStore:
    def __init__(self) -> None:
        self.redis_url = os.getenv("UPSTASH_REDIS_REST_URL", "").rstrip("/")
        self.redis_token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "")
        if bool(self.redis_url) != bool(self.redis_token):
            raise StoreError("Set both UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN.")
        if self.redis_url:
            self.prefix = os.getenv("JSON_STORE_PREFIX", "cosmicink:production").rstrip(":")
            self.path = None
        else:
            if os.getenv("VERCEL"):
                raise StoreError(
                    "Persistent storage is not configured. Set the Upstash Redis REST URL and token."
                )
            self.path = Path(os.getenv("JSON_DB_PATH", "data/cosmic_ink.json"))
            self.prefix = ""

    def _redis_command(self, command: list[str]) -> Any:
        request = urllib.request.Request(
            self.redis_url,
            data=json.dumps(command, separators=(",", ":")).encode(),
            headers={
                "Authorization": f"Bearer {self.redis_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise StoreError(f"Persistent JSON storage returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise StoreError("Could not reach persistent JSON storage.") from exc
        except json.JSONDecodeError as exc:
            raise StoreError("Persistent JSON storage returned an invalid response.") from exc
        if "error" in body:
            raise StoreError(f"Persistent JSON storage command failed: {body['error']}")
        return body.get("result")

    def _redis_keys(self) -> list[str]:
        return [f"{self.prefix}:{name}" for name in ("version", *DOCUMENTS)]

    def _read_redis(self) -> tuple[str, dict[str, Any]]:
        values = self._redis_command(["MGET", *self._redis_keys()])
        if not isinstance(values, list) or len(values) != len(DOCUMENTS) + 1:
            raise StoreError("Persistent JSON storage returned an incomplete snapshot.")
        version = values[0] or "0"
        state = copy.deepcopy(DEFAULT_STATE)
        for name, value in zip(DOCUMENTS, values[1:]):
            if value is not None:
                try:
                    state[name] = json.loads(value)
                except (TypeError, json.JSONDecodeError) as exc:
                    raise StoreError(f"Stored JSON document '{name}' is invalid.") from exc
        return str(version), state

    def read(self) -> dict[str, Any]:
        if self.redis_url:
            return self._read_redis()[1]
        assert self.path is not None
        with _local_lock:
            if not self.path.exists():
                return copy.deepcopy(DEFAULT_STATE)
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise StoreError("The local JSON database could not be read.") from exc
        if not isinstance(value, dict):
            raise StoreError("The local JSON database has an invalid structure.")
        return {**copy.deepcopy(DEFAULT_STATE), **value}

    def update(self, mutate: Callable[[dict[str, Any]], Any]) -> Any:
        if not self.redis_url:
            assert self.path is not None
            with _local_lock:
                state = self.read()
                result = mutate(state)
                self._write_local(state)
                return result

        for _ in range(12):
            version, state = self._read_redis()
            before = {name: json.dumps(state[name], ensure_ascii=False, separators=(",", ":")) for name in DOCUMENTS}
            result = mutate(state)
            changed = [
                (name, json.dumps(state[name], ensure_ascii=False, separators=(",", ":")))
                for name in DOCUMENTS
                if json.dumps(state[name], ensure_ascii=False, separators=(",", ":")) != before[name]
            ]
            if not changed:
                return result
            keys = [self._redis_keys()[0], *(f"{self.prefix}:{name}" for name, _ in changed)]
            args = [version, *(value for _, value in changed)]
            applied = self._redis_command(["EVAL", CAS_SCRIPT, str(len(keys)), *keys, *args])
            if applied == 1:
                return result
        raise StoreConflict("The JSON database changed repeatedly; please retry the request.")

    def _write_local(self, state: dict[str, Any]) -> None:
        assert self.path is not None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.tmp")
            temporary.write_text(
                json.dumps(state, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary.replace(self.path)
        except OSError as exc:
            raise StoreError("The local JSON database could not be saved.") from exc

    def check(self) -> None:
        if self.redis_url:
            if self._redis_command(["PING"]) != "PONG":
                raise StoreError("Persistent JSON storage health check failed.")

    def import_initial_state(self, state: dict[str, Any]) -> None:
        if self.redis_url:
            version, current = self._read_redis()
            if version != "0" or any(current[name] != DEFAULT_STATE[name] for name in DOCUMENTS):
                raise StoreError("The destination JSON database is not empty; refusing to overwrite it.")
            keys = [self._redis_keys()[0], *(f"{self.prefix}:{name}" for name in DOCUMENTS)]
            values = [json.dumps(state[name], ensure_ascii=False, separators=(",", ":")) for name in DOCUMENTS]
            result = self._redis_command(
                ["EVAL", CAS_SCRIPT, str(len(keys)), *keys, version, *values]
            )
            if result != 1:
                raise StoreConflict("The destination changed during import; no data was overwritten.")
            return
        assert self.path is not None
        with _local_lock:
            if self.path.exists():
                raise StoreError("The destination JSON database already exists; refusing to overwrite it.")
            self._write_local(state)


_store: JSONStore | None = None
_store_config: tuple[str, str, str, str] | None = None


def get_store() -> JSONStore:
    global _store, _store_config
    config = (
        os.getenv("UPSTASH_REDIS_REST_URL", ""),
        os.getenv("UPSTASH_REDIS_REST_TOKEN", ""),
        os.getenv("JSON_STORE_PREFIX", ""),
        os.getenv("JSON_DB_PATH", ""),
    )
    if _store is None or config != _store_config:
        _store = JSONStore()
        _store_config = config
    return _store
