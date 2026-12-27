import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="fixbhai-test-")
os.environ["DATABASE_URL"] = ""

import pytest
from fastapi.testclient import TestClient

from app import security
from app.db import Base, engine
from app.main import app


@pytest.fixture(autouse=True)
def fresh_state():
    security._failures.clear()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


@pytest.fixture
def signup():
    """signup("customer") or signup("technician", skills=[...]) gives a logged-in client."""
    count = 0

    def make(role, **tech):
        nonlocal count
        count += 1
        client = TestClient(app)
        body = {"role": role, "name": f"{role} {count}", "phone": f"017000000{count:02d}", "password": "secret1"}
        if role == "technician":
            body["technician"] = {"skills": ["electric"], "area": "Savar", "lat": 23.85, "lng": 90.26, **tech}
        r = client.post("/api/auth/register", json=body)
        assert r.status_code == 201, r.text
        client.phone = body["phone"]
        return client

    return make


@pytest.fixture
def post_job():
    def make(client, **over):
        body = {"category": "electric", "description": "No power in my house", "address": "House 5, Savar",
                "lat": 23.86, "lng": 90.27, "offer_price": 300, **over}
        r = client.post("/api/jobs", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    return make
