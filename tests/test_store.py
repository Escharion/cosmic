import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.store import DEFAULT_STATE, JSONStore, StoreError
from app.migrate_legacy import build_json_state


class JSONStoreTests(unittest.TestCase):
    def test_legacy_migration_preserves_records_and_changes_email_to_app_identity(self) -> None:
        rows = {
            "users": [
                {
                    "id": 8,
                    "username": "phantom",
                    "email": "private@example.test",
                    "password_hash": "salt:digest",
                    "is_admin": 0,
                    "is_public": 1,
                    "avatar": "",
                    "bio": "",
                    "created_at": "2025-01-01T00:00:00+00:00",
                }
            ],
            "sessions": [],
            "books": [
                {
                    "id": 12,
                    "title": "A Book",
                    "author": "Writer",
                    "description": "",
                    "cover": "moon",
                    "category": "Poetry",
                    "is_published": 1,
                    "created_by": None,
                    "created_at": "2025-01-01T00:00:00+00:00",
                    "updated_at": "2025-01-01T00:00:00+00:00",
                }
            ],
            "pages": [
                {"book_id": 12, "page_number": 2, "content": "Second"},
                {"book_id": 12, "page_number": 1, "content": "First"},
            ],
            "favorites": [{"user_id": 8, "book_id": 12, "created_at": "2025-01-02T00:00:00+00:00"}],
            "notifications": [],
            "reading_events": [],
            "scroll_messages": [],
            "analytics_state": [{"reset_at": "2025-01-01T00:00:00+00:00"}],
        }

        state = build_json_state(rows)

        self.assertEqual(state["users"]["8"]["email"], "phantom@cosmicink")
        self.assertEqual(state["users"]["8"]["password_hash"], "salt:digest")
        self.assertEqual(state["books"]["12"]["pages"], ["First", "Second"])
        self.assertIn("8:12", state["favorites"])
        self.assertEqual(state["meta"]["next_ids"]["users"], 8)
        self.assertEqual(state["meta"]["next_ids"]["books"], 12)

    def test_local_json_records_persist_between_store_instances(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.json"
            with patch.dict(
                os.environ,
                {
                    "JSON_DB_PATH": str(path),
                    "UPSTASH_REDIS_REST_URL": "",
                    "UPSTASH_REDIS_REST_TOKEN": "",
                },
                clear=False,
            ):
                first = JSONStore()
                first.update(lambda state: state["users"].__setitem__("1", {"id": 1, "username": "phantom"}))
                second = JSONStore()
                self.assertEqual(second.read()["users"]["1"]["username"], "phantom")
                self.assertTrue(path.is_file())

    def test_import_refuses_to_replace_existing_local_store(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.json"
            with patch.dict(
                os.environ,
                {
                    "JSON_DB_PATH": str(path),
                    "UPSTASH_REDIS_REST_URL": "",
                    "UPSTASH_REDIS_REST_TOKEN": "",
                },
                clear=False,
            ):
                store = JSONStore()
                store.update(lambda state: state["meta"].__setitem__("marker", "keep"))
                with self.assertRaises(StoreError):
                    store.import_initial_state(DEFAULT_STATE)
                self.assertEqual(store.read()["meta"]["marker"], "keep")

    def test_vercel_requires_a_configured_durable_store(self) -> None:
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "UPSTASH_REDIS_REST_URL": "",
                "UPSTASH_REDIS_REST_TOKEN": "",
            },
            clear=False,
        ):
            with self.assertRaisesRegex(StoreError, "Persistent storage is not configured"):
                JSONStore()

    def test_upstash_json_documents_use_version_checked_atomic_updates(self) -> None:
        with patch.dict(
            os.environ,
            {
                "UPSTASH_REDIS_REST_URL": "https://redis.example.test",
                "UPSTASH_REDIS_REST_TOKEN": "test-token",
                "JSON_STORE_PREFIX": "tests",
            },
            clear=False,
        ):
            store = JSONStore()
            values: dict[str, str] = {}

            def command(parts: list[str]) -> object:
                if parts[0] == "MGET":
                    return [values.get(key) for key in parts[1:]]
                if parts[0] == "EVAL":
                    key_count = int(parts[2])
                    keys = parts[3 : 3 + key_count]
                    args = parts[3 + key_count :]
                    version_key = keys[0]
                    version = values.get(version_key, "0")
                    if version != args[0]:
                        return 0
                    for key, value in zip(keys[1:], args[1:]):
                        values[key] = value
                    values[version_key] = str(int(version) + 1)
                    return 1
                if parts[0] == "PING":
                    return "PONG"
                raise AssertionError(f"Unexpected Redis command: {parts[0]}")

            with patch.object(store, "_redis_command", side_effect=command):
                store.update(
                    lambda state: state["users"].__setitem__(
                        "3", {"id": 3, "username": "ratty"}
                    )
                )
                store.update(
                    lambda state: state["books"].__setitem__("4", {"id": 4, "title": "New words"})
                )
                store.check()

                snapshot = store.read()
                self.assertEqual(snapshot["users"]["3"]["username"], "ratty")
                self.assertEqual(snapshot["books"]["4"]["title"], "New words")


if __name__ == "__main__":
    unittest.main()
