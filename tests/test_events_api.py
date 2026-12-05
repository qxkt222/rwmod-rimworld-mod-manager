"""API tests for the persisted console events (/api/events).

Deliberately does not import ``rwmod.server`` at module level: importing it
initialises logging against the real ``~/.rwmod.log``. The ``client`` fixture
from conftest imports the app inside its isolated per-test setup instead.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


def _post(client: TestClient, **overrides):
    body = {
        "level": "info",
        "category": "system",
        "message": "hello",
        "detail": "",
    }
    body.update(overrides)
    return client.post("/api/events", json=body)


class TestEventsWriteRead:
    def test_append_and_read_newest_first(self, client: TestClient):
        for i in range(3):
            resp = _post(client, message=f"msg-{i}", category="queue")
            assert resp.status_code == 200
            data = resp.json()
            assert data["ok"] is True
            item = data["item"]
            assert item["id"] > 0
            assert item["ts"].endswith("Z")
            assert item["message"] == f"msg-{i}"
            assert item["level"] == "info"
            assert item["category"] == "queue"
            assert item["detail"] == ""

        resp = client.get("/api/events")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        ids = [item["id"] for item in data["items"]]
        assert ids == sorted(ids, reverse=True)
        assert [item["message"] for item in data["items"]] == ["msg-2", "msg-1", "msg-0"]

    def test_detail_is_persisted(self, client: TestClient):
        resp = _post(client, level="error", category="download", detail="stack trace")
        assert resp.status_code == 200
        item = resp.json()["item"]
        fetched = client.get("/api/events").json()["items"][0]
        assert fetched == item
        assert fetched["detail"] == "stack trace"


class TestEventsPagination:
    def test_before_id_returns_older_rows(self, client: TestClient):
        for i in range(5):
            assert _post(client, message=f"m{i}").status_code == 200

        first = client.get("/api/events", params={"limit": 2}).json()
        first_ids = [item["id"] for item in first["items"]]
        assert len(first_ids) == 2

        older = client.get("/api/events", params={"limit": 2, "before_id": first_ids[-1]}).json()
        older_ids = [item["id"] for item in older["items"]]
        assert older_ids == sorted(older_ids, reverse=True)
        assert all(oid < first_ids[-1] for oid in older_ids)
        assert older["total"] == 5  # total is the whole table, not the page

    def test_limit_bounds(self, client: TestClient):
        assert _post(client).status_code == 200
        assert client.get("/api/events", params={"limit": 1}).status_code == 200
        assert client.get("/api/events", params={"limit": 500}).status_code == 200
        assert client.get("/api/events", params={"limit": 0}).status_code == 422
        assert client.get("/api/events", params={"limit": 501}).status_code == 422


class TestEventsClear:
    def test_clear_returns_deleted_count(self, client: TestClient):
        for _ in range(2):
            assert _post(client).status_code == 200

        resp = client.post("/api/events/clear")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "deleted": 2}

        after = client.get("/api/events").json()
        assert after == {"items": [], "total": 0}

    def test_clear_empty_table(self, client: TestClient):
        resp = client.post("/api/events/clear")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "deleted": 0}


class TestEventsValidation:
    @pytest.mark.parametrize("level", ["debug", "INFO", "", "fatal"])
    def test_invalid_level_422(self, client: TestClient, level: str):
        assert _post(client, level=level).status_code == 422

    @pytest.mark.parametrize("category", ["other", "Queue", "", "downloads"])
    def test_invalid_category_422(self, client: TestClient, category: str):
        assert _post(client, category=category).status_code == 422

    def test_message_too_long_422(self, client: TestClient):
        assert _post(client, message="x" * 501).status_code == 422

    def test_message_empty_422(self, client: TestClient):
        assert _post(client, message="").status_code == 422

    def test_detail_too_long_422(self, client: TestClient):
        assert _post(client, detail="x" * 4001).status_code == 422

    def test_missing_required_field_422(self, client: TestClient):
        resp = client.post("/api/events", json={"level": "info", "category": "system"})
        assert resp.status_code == 422
