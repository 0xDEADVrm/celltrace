from fastapi.testclient import TestClient

from app import auth
from app.db import Session
from app.main import app

PASSWORD = "correct horse battery"


def signed_in(username, role):
    with Session() as db:
        auth.save_user(db, username, "Test", role, PASSWORD)
        db.commit()
    c = TestClient(app)
    assert c.post("/api/login", json={"username": username, "password": PASSWORD}).status_code == 200
    return c
