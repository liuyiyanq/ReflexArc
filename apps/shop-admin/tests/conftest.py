import fakeredis
import pytest
from fastapi.testclient import TestClient
from shop_admin.app import create_app
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from tests.seed import T0, seed

RESET_TOKEN = "test-token"


@pytest.fixture
def db() -> Engine:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    seed(engine)
    return engine


@pytest.fixture
def client(db: Engine) -> TestClient:
    app = create_app(db, fakeredis.FakeRedis(decode_responses=True), reset_token=RESET_TOKEN)
    c = TestClient(app)
    c.post("/__reset", params={"seed": 1, "now": T0.isoformat()}, headers={"X-Reset-Token": RESET_TOKEN})
    return c
