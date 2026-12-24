import os
import tempfile
import unittest


_database = tempfile.TemporaryDirectory()
os.environ["JSON_DB_PATH"] = os.path.join(_database.name, "test.json")
os.environ.pop("UPSTASH_REDIS_REST_URL", None)
os.environ.pop("UPSTASH_REDIS_REST_TOKEN", None)
os.environ.pop("VERCEL", None)
os.environ["ADMIN_USERNAME"] = "ESCHARION"
os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["COOKIE_SECURE"] = "false"

from fastapi.testclient import TestClient

from app.main import app, sanitize_html


class CosmicInkAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_context.__exit__(None, None, None)
        _database.cleanup()

    def test_registration_login_and_unlimited_password_length(self) -> None:
        password = "long-secret-" * 30
        response = self.client.post(
            "/api/auth/signup",
            json={"username": "reader_one", "password": password},
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.cookies.get("cosmic_ink_session"))
        self.assertFalse(response.json()["user"]["is_admin"])
        self.assertEqual(response.json()["user"]["email"], "reader_one@cosmicink")

        self.client.post("/api/auth/logout")
        response = self.client.post(
            "/api/auth/login", json={"username": "reader_one@cosmicink", "password": password}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["username"], "reader_one")

    def test_signup_needs_no_email_and_generated_identity_is_case_insensitive(self) -> None:
        signup = self.client.post(
            "/api/auth/signup",
            json={"username": "phantom", "password": "reading"},
        )
        self.assertEqual(signup.status_code, 201)
        self.assertEqual(signup.json()["user"]["email"], "phantom@cosmicink")
        self.client.post("/api/auth/logout")
        login = self.client.post(
            "/api/auth/login",
            json={"username": "PHANTOM@COSMICINK", "password": "reading"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["user"]["username"], "phantom")
        self.assertEqual(
            self.client.post(
                "/api/auth/signup",
                json={"username": "phantom", "password": "other"},
            ).status_code,
            409,
        )

    def test_private_collection_is_hidden_from_other_readers(self) -> None:
        self.client.post(
            "/api/auth/signup",
            json={"username": "shelf_keeper", "email": "shelf@example.test", "password": "reading"},
        )
        books = self.client.get("/api/books").json()["books"]
        self.assertTrue(books)
        book_id = books[0]["id"]
        self.assertEqual(self.client.post(f"/api/books/{book_id}/favorite").status_code, 200)
        self.client.put("/api/collection/privacy", json={"is_public": False})
        self.assertFalse(self.client.get("/api/collection").json()["is_public"])

        other = TestClient(app)
        self.assertEqual(other.get("/api/collections/shelf_keeper").status_code, 404)
        self.assertNotIn(
            "shelf_keeper",
            [entry["owner"]["username"] for entry in other.get("/api/collections").json()["collections"]],
        )
        self.assertEqual(self.client.get("/api/collections/shelf_keeper").status_code, 200)
        other.close()

    def test_admin_can_write_and_published_markup_is_sanitized(self) -> None:
        self.client.post("/api/auth/logout")
        response = self.client.post(
            "/api/auth/login",
            json={"username": "ESCHARION", "password": "test-admin-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["user"]["is_admin"])
        analytics = self.client.get("/api/admin/analytics")
        self.assertEqual(analytics.status_code, 200)
        self.assertTrue({"most_liked", "most_read", "recent_users"}.issubset(analytics.json()))
        self.assertNotIn("comments", analytics.json())
        response = self.client.post(
            "/api/admin/books",
            json={
                "title": "The Quiet Gate",
                "cover": "data:image/png;base64,YQ==",
                "is_published": True,
                "pages": ['<script>alert(1)</script><div><b>Open</b> <i>the gate.</i></div><p onclick="bad()">Again.</p><img src=x onerror="bad()">'],
            },
        )
        self.assertEqual(response.status_code, 201)
        book_id = response.json()["book"]["id"]
        saved = self.client.get("/api/admin/books").json()["books"]
        content = next(book["pages"][0] for book in saved if book["id"] == book_id)
        self.assertNotIn("<script", content.lower())
        self.assertNotIn("onclick", content.lower())
        self.assertNotIn("<img", content.lower())
        self.assertIn("<p><b>Open</b> <i>the gate.</i></p>", content)
        self.assertEqual(next(book["author"] for book in saved if book["id"] == book_id), "Emmanuel")
        self.assertTrue(next(book["is_published"] for book in saved if book["id"] == book_id))
        self.assertIn(book_id, [book["id"] for book in self.client.get("/api/books").json()["books"]])
        self.assertIn('<span style="color:#d4a84f">gold ink</span>', sanitize_html('<font color="#d4a84f">gold ink</font>'))

    def test_comment_endpoints_are_removed(self) -> None:
        reader = TestClient(app)
        reader.post(
            "/api/auth/signup",
            json={"username": "comment_disabled", "email": "no-comments@example.test", "password": "reader"},
        )
        book_id = reader.get("/api/books").json()["books"][0]["id"]
        self.assertEqual(reader.get(f"/api/books/{book_id}/comments").status_code, 404)
        self.assertEqual(
            reader.post(f"/api/books/{book_id}/comments", json={"body": "This should not be saved."}).status_code,
            404,
        )
        self.assertEqual(reader.get("/api/collections/open_shelves").status_code, 404)
        self.assertEqual(
            reader.post(
                "/api/collections/open_shelves/comments",
                json={"body": "This should not be saved either."},
            ).status_code,
            404,
        )
        self.assertEqual(reader.get("/api/admin/book-comments").status_code, 404)
        reader.close()

    def test_published_books_create_user_notifications(self) -> None:
        reader = TestClient(app)
        other_reader = TestClient(app)
        admin = TestClient(app)
        self.assertEqual(
            reader.post(
                "/api/auth/signup",
                json={"username": "notice_reader", "email": "notice@example.test", "password": "reading"},
            ).status_code,
            201,
        )
        self.assertEqual(
            other_reader.post(
                "/api/auth/signup",
                json={"username": "notice_other", "email": "notice-other@example.test", "password": "reading"},
            ).status_code,
            201,
        )
        self.assertEqual(
            admin.post(
                "/api/auth/login",
                json={"username": "ESCHARION", "password": "test-admin-password"},
            ).status_code,
            200,
        )

        published = admin.post(
            "/api/admin/books",
            json={"title": "A New Constellation", "is_published": True, "pages": ["<p>New words.</p>"]},
        )
        self.assertEqual(published.status_code, 201)
        book_id = published.json()["book"]["id"]
        reader_notices = reader.get("/api/notifications").json()
        other_notices = other_reader.get("/api/notifications").json()
        notice = next(item for item in reader_notices["notifications"] if item["book_id"] == book_id)
        other_notice = next(item for item in other_notices["notifications"] if item["book_id"] == book_id)
        self.assertEqual(notice["title"], "A New Constellation")
        self.assertIsNone(notice["read_at"])
        self.assertIsNone(other_notice["read_at"])
        self.assertGreaterEqual(reader_notices["unread_count"], 1)

        self.assertEqual(
            other_reader.post(f"/api/notifications/{notice['id']}/read").status_code,
            404,
        )
        self.assertEqual(reader.post(f"/api/notifications/{notice['id']}/read").status_code, 200)
        read_notice = next(
            item for item in reader.get("/api/notifications").json()["notifications"]
            if item["id"] == notice["id"]
        )
        self.assertIsNotNone(read_notice["read_at"])

        draft = admin.post(
            "/api/admin/books",
            json={"title": "A Quiet Draft", "is_published": False, "pages": ["<p>Not yet.</p>"]},
        ).json()["book"]
        self.assertNotIn(
            draft["id"],
            [item["book_id"] for item in reader.get("/api/notifications").json()["notifications"]],
        )
        published_draft = {
            "title": draft["title"],
            "description": draft["description"],
            "cover": draft["cover"],
            "category": draft["category"],
            "is_published": True,
            "pages": ["<p>Ready now.</p>"],
        }
        self.assertEqual(
            admin.put(f"/api/admin/books/{draft['id']}", json=published_draft).status_code,
            200,
        )
        self.assertTrue(
            any(item["book_id"] == draft["id"] for item in reader.get("/api/notifications").json()["notifications"])
        )
        self.assertTrue(
            any(item["book_id"] == draft["id"] for item in other_reader.get("/api/notifications").json()["notifications"])
        )

        published_book = published.json()["book"]
        self.assertEqual(
            admin.put(
                f"/api/admin/books/{book_id}",
                json={
                    "title": published_book["title"],
                    "description": published_book["description"],
                    "cover": published_book["cover"],
                    "category": published_book["category"],
                    "is_published": True,
                    "pages": ["<p>Updated words.</p>"],
                },
            ).status_code,
            200,
        )
        reader_book_notices = [
            item for item in reader.get("/api/notifications").json()["notifications"]
            if item["book_id"] == book_id
        ]
        self.assertEqual(len(reader_book_notices), 1)
        reader.close()
        other_reader.close()
        admin.close()

    def test_analytics_reset_preserves_saved_books_and_scroll_inbox(self) -> None:
        reader = TestClient(app)
        reader.post(
            "/api/auth/signup",
            json={"username": "reset_reader", "email": "reset@example.test", "password": "reading"},
        )
        book_id = reader.get("/api/books").json()["books"][0]["id"]
        reader.post(f"/api/books/{book_id}/favorite")
        reader.get(f"/api/books/{book_id}")
        reader.post("/api/scrolls", json={"subject": "Before reset", "body": "Keep this message."})

        admin = TestClient(app)
        admin.post(
            "/api/auth/login",
            json={"username": "ESCHARION", "password": "test-admin-password"},
        )
        self.assertEqual(admin.get("/api/admin/analytics").json()["counts"]["saved"], 1)
        self.assertEqual(admin.post("/api/admin/analytics/reset").status_code, 200)

        analytics = admin.get("/api/admin/analytics").json()
        for key in (
            "users",
            "new_users",
            "active_users",
            "weekly_active_users",
            "monthly_active_users",
            "books",
            "drafts",
            "saved",
            "reads",
            "public_collections",
            "received_scrolls",
            "unread_scrolls",
        ):
            self.assertEqual(analytics["counts"][key], 0, key)
        self.assertEqual(analytics["recent_users"], [])
        self.assertEqual(analytics["most_liked"], [])
        self.assertEqual(analytics["most_read"], [])
        self.assertTrue(
            all(day[key] == 0 for day in analytics["activity"] for key in ("reads", "saves", "signups"))
        )
        self.assertEqual(analytics["categories"], [])

        self.assertEqual(len(reader.get("/api/collection").json()["books"]), 1)
        self.assertTrue(
            next(book for book in reader.get("/api/books").json()["books"] if book["id"] == book_id)["is_favorite"]
        )
        self.assertEqual(admin.get("/api/admin/scrolls").json()["total"], 1)
        self.assertEqual(
            next(book for book in reader.get("/api/books").json()["books"] if book["id"] == book_id)["likes"],
            0,
        )

        reader.get(f"/api/books/{book_id}")
        self.assertEqual(admin.get("/api/admin/analytics").json()["counts"]["reads"], 1)
        reader.close()
        admin.close()

    def test_admin_can_delete_book_and_non_admin_cannot(self) -> None:
        admin = TestClient(app)
        admin.post(
            "/api/auth/login",
            json={"username": "ESCHARION", "password": "test-admin-password"},
        )
        created = admin.post(
            "/api/admin/books",
            json={
                "title": "A Volume to Remove",
                "cover": "data:image/png;base64,YQ==",
                "is_published": True,
                "pages": ["<p>Gone from the shelves.</p>"],
            },
        )
        book_id = created.json()["book"]["id"]
        self.assertIn(book_id, [book["id"] for book in admin.get("/api/books").json()["books"]])

        reader = TestClient(app)
        reader.post(
            "/api/auth/signup",
            json={"username": "book_reader", "email": "book-reader@example.test", "password": "reading"},
        )
        reader.post(f"/api/books/{book_id}/favorite")
        self.assertEqual(reader.delete(f"/api/admin/books/{book_id}").status_code, 403)

        self.assertEqual(admin.delete(f"/api/admin/books/{book_id}").status_code, 200)
        self.assertEqual(admin.delete(f"/api/admin/books/{book_id}").status_code, 404)
        self.assertNotIn(book_id, [book["id"] for book in admin.get("/api/books").json()["books"]])
        self.assertNotIn(book_id, [book["id"] for book in admin.get("/api/admin/books").json()["books"]])
        self.assertNotIn(book_id, [book["id"] for book in reader.get("/api/collection").json()["books"]])
        reader.close()
        admin.close()

    def test_scroll_messages_are_saved_and_admin_can_read_them(self) -> None:
        reader = TestClient(app)
        self.assertEqual(
            reader.post("/api/scrolls", json={"subject": "Hello", "body": "A note for the keeper."}).status_code,
            401,
        )
        self.assertEqual(
            reader.post(
                "/api/auth/signup",
                json={"username": "scroll_sender", "email": "scroll@example.test", "password": "reading"},
            ).status_code,
            201,
        )
        sent = reader.post(
            "/api/scrolls",
            json={"subject": "A kind word", "body": "The moonlit pages made my evening."},
        )
        self.assertEqual(sent.status_code, 201)
        self.assertEqual(reader.get("/api/admin/scrolls").status_code, 403)
        self.assertEqual(
            reader.post("/api/scrolls", json={"subject": "", "body": "   "}).status_code,
            422,
        )

        admin = TestClient(app)
        self.assertEqual(
            admin.post(
                "/api/auth/login",
                json={"username": "ESCHARION", "password": "test-admin-password"},
            ).status_code,
            200,
        )
        inbox = admin.get("/api/admin/scrolls").json()
        self.assertGreaterEqual(inbox["total"], 1)
        received = next(scroll for scroll in inbox["scrolls"] if scroll["sender_username"] == "scroll_sender")
        self.assertEqual(received["subject"], "A kind word")
        self.assertIsNone(received["read_at"])
        self.assertEqual(admin.get("/api/admin/analytics").json()["counts"]["unread_scrolls"], 1)

        detail = admin.get(f"/api/admin/scrolls/{sent.json()['id']}").json()["scroll"]
        self.assertEqual(detail["body"], "The moonlit pages made my evening.")
        self.assertIsNotNone(detail["read_at"])
        self.assertEqual(admin.get("/api/admin/analytics").json()["counts"]["unread_scrolls"], 0)
        self.assertEqual(admin.get("/api/admin/scrolls/9999").status_code, 404)
        reader.close()
        admin.close()

    def test_regular_user_cannot_open_scriptorium(self) -> None:
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/signup",
            json={"username": "ordinary_reader", "email": "ordinary@example.test", "password": "reader"},
        )
        self.assertEqual(self.client.get("/api/admin/analytics").status_code, 403)

    def test_public_collection_profile_without_comments(self) -> None:
        keeper = TestClient(app)
        visitor = TestClient(app)
        keeper.post(
            "/api/auth/signup",
            json={"username": "open_shelves", "email": "open@example.test", "password": "reader"},
        )
        book_id = keeper.get("/api/books").json()["books"][0]["id"]
        keeper.post(f"/api/books/{book_id}/favorite")
        keeper.put(
            "/api/profile",
            json={
                "avatar": "https://images.example.test/portrait.png",
                "bio": "Gatherer of verses",
                "collection_name": "The Quiet Constellation",
            },
        )
        self.assertEqual(
            keeper.get("/api/me").json()["user"]["collection_name"],
            "The Quiet Constellation",
        )
        public = visitor.get("/api/collections").json()["collections"]
        owner = next(item["owner"] for item in public if item["owner"]["username"] == "open_shelves")
        self.assertEqual(owner["bio"], "Gatherer of verses")
        self.assertEqual(owner["avatar"], "https://images.example.test/portrait.png")
        self.assertEqual(owner["collection_name"], "The Quiet Constellation")
        self.assertEqual(
            visitor.get(f"/api/books/{book_id}").json()["book"]["title"],
            keeper.get(f"/api/books/{book_id}").json()["book"]["title"],
        )
        self.assertEqual(
            visitor.get("/api/collections/open_shelves").json()["books"][0]["id"],
            book_id,
        )

        rejected_name = keeper.put(
            "/api/profile",
            json={"collection_name": "   "},
        )
        self.assertEqual(rejected_name.status_code, 422)

        keeper.close()
        visitor.close()

    def test_account_settings_and_confirmed_deletion(self) -> None:
        client = TestClient(app)
        signup = client.post(
            "/api/auth/signup",
            json={"username": "delete_me", "email": "delete@example.test", "password": "reading"},
        )
        self.assertEqual(signup.status_code, 201)
        account = client.get("/api/me").json()["user"]
        self.assertEqual(account["email"], "delete_me@cosmicink")
        self.assertTrue(account["is_public"])
        book_id = client.get("/api/books").json()["books"][0]["id"]
        client.post(f"/api/books/{book_id}/favorite")

        rejected = client.request("DELETE", "/api/account", json={"password": "wrong"})
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(client.get("/api/collection").status_code, 200)

        deleted = client.request("DELETE", "/api/account", json={"password": "reading"})
        self.assertEqual(deleted.status_code, 200)
        self.assertIsNone(client.get("/api/me").json()["user"])
        self.assertEqual(client.get("/api/collection").status_code, 401)
        self.assertEqual(
            client.post(
                "/api/auth/login",
                json={"username": "delete_me", "password": "reading"},
            ).status_code,
            401,
        )
        client.close()

    def test_admin_account_cannot_be_deleted_from_user_settings(self) -> None:
        admin = TestClient(app)
        admin.post(
            "/api/auth/login",
            json={"username": "ESCHARION", "password": "test-admin-password"},
        )
        response = admin.request("DELETE", "/api/account", json={"password": "test-admin-password"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(admin.get("/api/me").json()["user"]["is_admin"])
        admin.close()


if __name__ == "__main__":
    unittest.main()
