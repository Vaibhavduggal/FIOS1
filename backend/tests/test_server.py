"""Server mode: password on every page and call, and the data export the home computer syncs from."""
from __future__ import annotations

import base64
import io
import tarfile

import pytest
from fastapi.testclient import TestClient

from app import main
from app.signals import ledger


def _auth(pw: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"me:{pw}".encode()).decode()}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "LOCAL_DIR", tmp_path)
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "2026-12-14.json").write_text('{"date": "2026-12-14"}')
    (tmp_path / "minutes" / "1m").mkdir(parents=True)
    (tmp_path / "minutes" / "1m" / "2026-12-14.json.gz").write_bytes(b"gz")
    (tmp_path / "ledger" / "x.json.part").write_text("half")
    return TestClient(main.app)


def test_password_guards_everything_but_health(client, monkeypatch):
    monkeypatch.setenv("FIOS_PASSWORD", "s3cret")
    assert client.get("/health").status_code == 200
    r = client.get("/api/export")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    assert client.get("/api/export", headers=_auth("wrong")).status_code == 401
    assert client.get("/", headers=_auth("wrong")).status_code == 401
    assert client.get("/api/export", headers=_auth("s3cret")).status_code == 200


def test_no_password_on_your_own_computer(client, monkeypatch):
    monkeypatch.delenv("FIOS_PASSWORD", raising=False)
    assert client.get("/api/export").status_code == 200


def test_export_holds_every_record_and_no_half_written_file(client, monkeypatch):
    monkeypatch.delenv("FIOS_PASSWORD", raising=False)
    r = client.get("/api/export")
    names = tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz").getnames()
    assert sorted(names) == ["ledger/2026-12-14.json", "minutes/1m/2026-12-14.json.gz"]
