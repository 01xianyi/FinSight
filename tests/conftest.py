import os
import secrets
import tempfile
from pathlib import Path

import pytest

# Configure an isolated database and report directory before importing the app.
_test_workspace = tempfile.TemporaryDirectory(prefix="fin-report-tests-")
_test_root = Path(_test_workspace.name)
os.environ["DATABASE_URL"] = "sqlite:///" + (_test_root / "test.db").as_posix()
os.environ["FIN_REPORT_HOME"] = str(_test_root)
os.environ["FLASK_SECRET_KEY"] = secrets.token_hex(32)

import app as web


@pytest.fixture
def client():
    web.app.config["TESTING"] = True
    with web.app.app_context():
        web.db.drop_all()
        web.initialize_database()
    yield web.app.test_client()
    with web.app.app_context():
        web.db.session.remove()


@pytest.fixture
def logged_in(client):
    credentials = {"username": "demo", "password": secrets.token_hex(12)}
    registration = client.post("/register", data={**credentials, "confirmPassword": credentials["password"]})
    assert registration.status_code == 302
    response = client.post("/login", data=credentials)
    assert response.status_code == 302
    return client


def pytest_sessionfinish(session, exitstatus):
    with web.app.app_context():
        web.db.session.remove()
        web.db.engine.dispose()
    _test_workspace.cleanup()
