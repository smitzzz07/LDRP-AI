import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from rag import admin_documents
from rag.admin import router as admin_router
from rag.auth import create_captcha, hash_password, router as auth_router
from rag.database import Base, get_db
from rag.models import User


class AdminPanelTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        engine = create_engine(f"sqlite:///{folder / 'accounts.db'}")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            password_hash = hash_password("example-password")
            db.add_all([
                User(id=1, name="Administrator", email="admin@example.com", password_hash=password_hash),
                User(id=2, name="Regular user", email="user@example.com", password_hash=password_hash),
            ])
            db.commit()

        def sessions():
            with Session(engine) as db:
                yield db

        self.enterContext(patch.dict(os.environ, {"LDRP_KB_ADMIN_IDS": "1"}))
        self.enterContext(patch("rag.auth.RECAPTCHA_SECRET_KEY", ""))
        self.raw = folder / "raw"
        self.raw.mkdir()
        self.archive = folder / "archive"
        self.enterContext(patch.multiple(admin_documents, RAW=self.raw, ARCHIVE=self.archive))
        app = FastAPI()
        app.include_router(auth_router)
        app.include_router(admin_router)
        app.dependency_overrides[get_db] = sessions
        self.client = self.enterContext(TestClient(app))

    def login(self, email, endpoint="/api/admin/login"):
        question, token = create_captcha()
        answer = sum(map(int, re.findall(r"\d+", question)))
        return self.client.post(endpoint, json={
            "email": email, "password": "example-password",
            "captcha_token": token, "captcha_answer": str(answer),
        })

    def headers(self, email="admin@example.com", endpoint="/api/admin/login"):
        response = self.login(email, endpoint)
        self.assertEqual(response.status_code, 200, response.text)
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def test_regular_users_cannot_administer_and_suspension_invalidates_access(self):
        self.assertEqual(self.client.get("/api/admin/users").status_code, 401)
        self.assertEqual(self.login("user@example.com").status_code, 403)
        regular = self.headers("user@example.com", "/api/auth/login")
        self.assertEqual(self.client.get("/api/admin/users", headers=regular).status_code, 403)
        admin = self.headers()
        self.assertEqual(self.client.get("/api/admin/users?q=regular", headers=admin).json()["total"], 1)
        self.assertEqual(self.client.patch("/api/admin/users/1", headers=admin, json={"suspended": True}).status_code, 409)
        self.assertEqual(self.client.patch("/api/admin/users/2", headers=admin, json={"suspended": True}).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=regular).status_code, 403)
        self.assertEqual(self.login("user@example.com", "/api/auth/login").status_code, 403)
        self.assertEqual(self.client.patch("/api/admin/users/2", headers=admin, json={"suspended": False}).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=regular).status_code, 200)
        actions = [row["action"] for row in self.client.get("/api/admin/logs", headers=admin).json()["audit"]]
        self.assertEqual(actions, ["user.reactivate", "user.suspend", "admin.sign_in"])

    def test_library_pdf_can_be_added_downloaded_archived_and_restored(self):
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 60), "Institutional library fixture")
            data = pdf.tobytes()
        admin = self.headers()
        files = {"file": ("fixture.pdf", data, "application/pdf")}
        self.assertEqual(self.client.post("/api/admin/documents", headers=admin, files=files).status_code, 201)
        self.assertEqual(self.client.post("/api/admin/documents", headers=admin, files=files).status_code, 409)
        base = "/api/admin/documents/file/fixture.pdf"
        self.assertEqual(self.client.get(base, headers=admin).content, data)
        self.assertEqual(self.client.post(f"{base}/archive", headers=admin).status_code, 200)
        self.assertFalse((self.raw / "fixture.pdf").exists())
        self.assertEqual(self.client.get(f"{base}?archived=true", headers=admin).content, data)
        self.assertEqual(self.client.post(f"{base}/restore", headers=admin).status_code, 200)
        self.assertEqual((self.raw / "fixture.pdf").read_bytes(), data)
