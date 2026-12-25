import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.stripe_sim import stripe


@pytest.fixture
def client(tmp_path):
    db_path = tmp_path / "test.db"
    stripe.reset()
    init_db(f"sqlite:///{db_path}")
    with TestClient(app) as test_client:
        yield test_client
    stripe.reset()
