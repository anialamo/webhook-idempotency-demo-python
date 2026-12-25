import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app
from app.stripe_sim import stripe


@pytest.fixture
def client(tmp_path):
    """
    Prepara cada test desde cero.
    Crea una base SQLite temporal, reinicia el Stripe simulado
    y entrega un TestClient para llamar a la API sin levantar uvicorn.
    Al terminar, vuelve a limpiar Stripe.
    """
    db_path = tmp_path / "test.db"
    stripe.reset()
    init_db(f"sqlite:///{db_path}")
    with TestClient(app) as test_client:
        yield test_client
    stripe.reset()
