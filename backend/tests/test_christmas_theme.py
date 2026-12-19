import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI

from app import auth
from app.database import get_db
from app.routers import system_admin_routes


PUBLIC_URL = "/api/appearance/christmas"
ADMIN_URL = "/api/admin/christmas-theme"


class ChristmasThemeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.config_file = Path(folder) / "new" / "christmas.json"
        self.enterContext(patch.object(system_admin_routes, "CHRISTMAS_FILE", self.config_file))
        self.audit = self.enterContext(patch.object(system_admin_routes.audit_middleware, "log_event"))
        self.app = FastAPI()
        self.app.include_router(system_admin_routes.router)
        self.app.include_router(system_admin_routes.appearance_router)
        self.app.dependency_overrides[get_db] = lambda: None

    async def request(self, method, path, body=None):
        sent = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "server": ("localhost", 80),
            "client": ("127.0.0.1", 12000),
            "scheme": "http",
            "root_path": "",
        }

        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

        async def send(message):
            sent.append(message)

        await asyncio.wait_for(self.app(scope, receive, send), timeout=5)
        status = next(message["status"] for message in sent if message["type"] == "http.response.start")
        payload = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
        return status, json.loads(payload)

    def sign_in_as(self, role):
        user = SimpleNamespace(id=1, email=f"{role}@example.invalid", role=role)
        self.app.dependency_overrides[auth.get_current_user] = lambda: user
        return user

    async def test_december_default_only_applies_before_an_admin_choice(self):
        with patch.object(system_admin_routes, "now_ist") as now:
            now.return_value.month = 11
            self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": False}))
            now.return_value.month = 12
            self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": True}))
            self.sign_in_as("admin")
            await self.request("PUT", ADMIN_URL, {"enabled": False})
            self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": False}))

    async def test_corrupt_setting_returns_error_until_replaced(self):
        self.config_file.parent.mkdir()
        self.config_file.write_text("invalid", encoding="utf-8")
        status, _ = await self.request("GET", PUBLIC_URL)
        self.assertEqual(status, 503)
        self.sign_in_as("admin")
        self.assertEqual(await self.request("PUT", ADMIN_URL, {"enabled": True}), (200, {"enabled": True}))
        self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": True}))

    async def test_public_status_is_available_without_sign_in(self):
        self.config_file.parent.mkdir()
        self.config_file.write_text(
            json.dumps({"enabled": True, "changed_by": "admin@example.invalid"}),
            encoding="utf-8",
        )

        self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": True}))
        self.audit.assert_not_called()

    async def test_guest_and_standard_user_cannot_change_setting(self):
        status, _ = await self.request("PUT", ADMIN_URL, {"enabled": True})
        self.assertEqual(status, 401)

        self.sign_in_as("user")
        status, _ = await self.request("PUT", ADMIN_URL, {"enabled": True})
        self.assertEqual(status, 403)
        self.assertFalse(self.config_file.exists())
        self.audit.assert_not_called()

    async def test_admin_can_persist_on_and_off_and_each_change_is_audited(self):
        admin = self.sign_in_as("admin")

        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.audit.reset_mock()
                status, _ = await self.request("PUT", ADMIN_URL, {"enabled": enabled})
                self.assertEqual(status, 200)
                self.assertIs(json.loads(self.config_file.read_text(encoding="utf-8"))["enabled"], enabled)
                self.assertEqual(await self.request("GET", PUBLIC_URL), (200, {"enabled": enabled}))
                self.audit.assert_called_once()
                self.assertIs(self.audit.call_args.kwargs["user"], admin)
                self.assertIs(self.audit.call_args.kwargs["details"]["enabled"], enabled)

    async def test_admin_must_send_a_json_boolean(self):
        self.sign_in_as("admin")

        for body in ({}, {"enabled": None}, {"enabled": 1}, {"enabled": "true"}):
            with self.subTest(body=body):
                status, _ = await self.request("PUT", ADMIN_URL, body)
                self.assertEqual(status, 422)
        self.assertFalse(self.config_file.exists())
        self.audit.assert_not_called()
