"""API tests for the local-modification conflicts endpoints.

Deliberately does not import ``rwmod.server`` at module level (same reason as
test_events_api.py: importing it initialises logging against the real home).
The ``client`` fixture from conftest imports the app inside its isolated setup.

``_resolve_conflict`` is monkeypatched on the router module: the parallel
engine module is developed separately, so these tests pin the router contract
(validation, 404/409/422, queue notification, event, response) only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rwmod.database import (
    create_pending_conflict,
    delete_pending_conflict,
    events_list,
    get_conn,
    get_pending_conflict,
)
from rwmod.deps import get_queue
from rwmod.routers import conflicts as conflicts_router


class _FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def mark_conflict_resolved(self, instance_id: str, workshop_id: str) -> None:
        self.calls.append((instance_id, workshop_id))


FILES_TWO: list[dict[str, Any]] = [
    {"path": "About/About.xml", "reason": "modified", "old_sha1": "old1", "new_sha1": "new1"},
    {"path": "Textures/extra.png", "reason": "added", "old_sha1": None, "new_sha1": None},
]


@pytest.fixture
def fake_queue(client: TestClient) -> Iterator[_FakeQueue]:
    """Inject a recording queue through FastAPI's dependency override."""
    from rwmod.server import app

    queue = _FakeQueue()
    app.dependency_overrides[get_queue] = lambda: queue
    try:
        yield queue
    finally:
        app.dependency_overrides.pop(get_queue, None)


@pytest.fixture
def resolve_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Monkeypatch ``_resolve_conflict`` to record calls and delete the row."""
    calls: list[dict[str, Any]] = []

    def fake_resolve(row: dict, decisions: list[dict[str, str]]) -> int:
        calls.append({"row": row, "decisions": decisions})
        # The real engine owns the merge AND deleting the pending row.
        delete_pending_conflict(int(row["id"]))
        return 3

    monkeypatch.setattr(conflicts_router, "_resolve_conflict", fake_resolve)
    return calls


def _make_conflict(
    instance_id: str = "default",
    workshop_id: str = "3540066516",
    files: list[dict[str, Any]] | None = None,
) -> int:
    return create_pending_conflict(
        instance_id,
        workshop_id,
        "Some Mod",
        f"C:/staging/{instance_id}/{workshop_id}",
        "manifest-1",
        FILES_TWO if files is None else files,
    )


class TestListConflicts:
    def test_empty(self, client: TestClient):
        resp = client.get("/api/conflicts")
        assert resp.status_code == 200
        assert resp.json() == {"conflicts": []}

    def test_lists_pending_rows_with_mapped_fields(self, client: TestClient):
        first = _make_conflict("alpha", "111")
        second = _make_conflict("beta", "222", files=[FILES_TWO[0]])
        resolved = _make_conflict("alpha", "333")
        conn = get_conn()
        conn.execute("UPDATE pending_conflicts SET status='resolved' WHERE id=?", (resolved,))
        conn.commit()

        resp = client.get("/api/conflicts")
        assert resp.status_code == 200
        conflicts = resp.json()["conflicts"]
        assert [c["id"] for c in conflicts] == [first, second]

        item = conflicts[0]
        assert set(item) == {
            "id",
            "instance_id",
            "workshop_id",
            "folder",
            "staging_dir",
            "manifest_id",
            "files",
            "status",
            "created_at",
        }
        assert item["instance_id"] == "alpha"
        assert item["workshop_id"] == "111"
        assert item["folder"] == "Some Mod"
        assert item["staging_dir"] == "C:/staging/alpha/111"
        assert item["manifest_id"] == "manifest-1"
        assert item["status"] == "pending"
        assert isinstance(item["created_at"], int)
        assert item["files"] == FILES_TWO

        assert conflicts[1]["instance_id"] == "beta"
        assert conflicts[1]["files"] == [FILES_TWO[0]]


class TestResolveConflict:
    def test_success_flow(self, client: TestClient, fake_queue: _FakeQueue, resolve_calls):
        cid = _make_conflict("alpha", "3540066516")
        decisions = [
            {"path": "About/About.xml", "action": "overwrite"},
            {"path": "Textures/extra.png", "action": "keep"},
        ]
        resp = client.post(f"/api/conflicts/{cid}/resolve", json={"decisions": decisions})

        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True, "id": cid, "status": "resolved", "installed": 3}

        # The engine received the stored row (with parsed files) + decisions.
        assert len(resolve_calls) == 1
        row = resolve_calls[0]["row"]
        assert row["id"] == cid
        assert row["files"] == FILES_TWO
        assert resolve_calls[0]["decisions"] == decisions

        # Queue item marked done via queue.mark_conflict_resolved.
        assert fake_queue.calls == [("alpha", "3540066516")]

        # System event written with the conflict id and workshop id.
        events = events_list(limit=5)
        assert len(events) == 1
        event = events[0]
        assert event["level"] == "success"
        assert event["category"] == "system"
        assert "3540066516" in event["message"]
        assert json.loads(event["detail"]) == {
            "conflict_id": cid,
            "workshop_id": "3540066516",
        }

        # The engine deleted the pending row → gone from DB and from GET.
        assert get_pending_conflict(cid) is None
        assert client.get("/api/conflicts").json() == {"conflicts": []}

    def test_engine_error_does_not_notify_queue_or_write_event(
        self, client: TestClient, fake_queue: _FakeQueue, monkeypatch: pytest.MonkeyPatch
    ):
        cid = _make_conflict()

        def boom(row: dict, decisions: list[dict[str, str]]) -> int:
            raise OSError("disk full")

        monkeypatch.setattr(conflicts_router, "_resolve_conflict", boom)
        client._transport.raise_server_exceptions = False
        try:
            resp = client.post(
                f"/api/conflicts/{cid}/resolve",
                json={"decisions": [{"path": f["path"], "action": "keep"} for f in FILES_TWO]},
            )
        finally:
            client._transport.raise_server_exceptions = True
        assert resp.status_code == 500
        assert fake_queue.calls == []
        assert events_list(limit=5) == []
        assert get_pending_conflict(cid) is not None

    def test_unknown_id_is_404(self, client: TestClient, fake_queue: _FakeQueue, resolve_calls):
        resp = client.post(
            "/api/conflicts/999999/resolve",
            json={"decisions": []},
        )
        assert resp.status_code == 404
        body = resp.json()
        assert body["error"] == "ModNotFoundError"
        assert "999999" in body["detail"]
        assert resolve_calls == []
        assert fake_queue.calls == []

    def test_already_resolved_is_409(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict()
        conn = get_conn()
        conn.execute("UPDATE pending_conflicts SET status='resolved' WHERE id=?", (cid,))
        conn.commit()

        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": f["path"], "action": "keep"} for f in FILES_TWO]},
        )
        assert resp.status_code == 409
        assert resp.json()["error"] == "ConflictError"
        assert resolve_calls == []
        assert fake_queue.calls == []

    def test_missing_decision_is_422_client_error(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict()
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": "About/About.xml", "action": "keep"}]},
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "ValidationError"
        assert "Textures/extra.png" in body["detail"]
        assert resolve_calls == []
        assert fake_queue.calls == []
        # Still pending after a rejected request.
        row = get_pending_conflict(cid)
        assert row is not None and row["status"] == "pending"

    def test_unknown_path_is_422(self, client: TestClient, fake_queue: _FakeQueue, resolve_calls):
        cid = _make_conflict()
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={
                "decisions": [
                    {"path": "About/About.xml", "action": "keep"},
                    {"path": "Textures/extra.png", "action": "keep"},
                    {"path": "not/in/conflict.txt", "action": "overwrite"},
                ]
            },
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "ValidationError"
        assert "not/in/conflict.txt" in body["detail"]
        assert resolve_calls == []
        assert fake_queue.calls == []

    def test_duplicate_decision_is_422(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict()
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={
                "decisions": [
                    {"path": "About/About.xml", "action": "keep"},
                    {"path": "About/About.xml", "action": "overwrite"},
                    {"path": "Textures/extra.png", "action": "keep"},
                ]
            },
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "ValidationError"
        assert "About/About.xml" in body["detail"]
        assert resolve_calls == []
        assert fake_queue.calls == []

    def test_invalid_action_is_422_by_pydantic(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict()
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={
                "decisions": [
                    {"path": "About/About.xml", "action": "delete"},
                    {"path": "Textures/extra.png", "action": "keep"},
                ]
            },
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "ValidationError"
        assert "action" in body["detail"]
        assert resolve_calls == []
        assert fake_queue.calls == []
        assert get_pending_conflict(cid) is not None

    def test_empty_files_conflict_resolves_with_empty_decisions(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict("alpha", "9", files=[])
        resp = client.post(f"/api/conflicts/{cid}/resolve", json={"decisions": []})
        assert resp.status_code == 200
        assert resp.json()["installed"] == 3
        assert resolve_calls[0]["decisions"] == []
        assert fake_queue.calls == [("alpha", "9")]

    def test_missing_conflict_row_deleted_means_404(
        self, client: TestClient, fake_queue: _FakeQueue, resolve_calls
    ):
        cid = _make_conflict()
        conn = get_conn()
        conn.execute("DELETE FROM pending_conflicts WHERE id=?", (cid,))
        conn.commit()
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": f["path"], "action": "keep"} for f in FILES_TWO]},
        )
        assert resp.status_code == 404

    def test_non_numeric_id_is_422(self, client: TestClient, fake_queue: _FakeQueue):
        resp = client.post("/api/conflicts/abc/resolve", json={"decisions": []})
        assert resp.status_code == 422
        assert resp.json()["error"] == "ValidationError"


class TestResolveRoutePreValidation:
    """Real engine through the route: unresolvable staging maps to 409/404."""

    def _stage_missing_manifest(self, tmp_path: Path) -> tuple[int, Path]:
        staging = tmp_path / "staging" / "default" / "3540066516"
        staging.mkdir(parents=True, exist_ok=True)
        target = tmp_path / "Mods" / "Some Mod"
        (target / "About").mkdir(parents=True, exist_ok=True)
        local = target / "About" / "About.xml"
        local.write_bytes(b"LOCAL")
        cid = create_pending_conflict(
            "default",
            "3540066516",
            "Some Mod",
            str(staging),
            "manifest-1",
            [{"path": "About/About.xml", "reason": "modified", "old_sha1": "o", "new_sha1": "n"}],
        )
        return cid, local

    def test_missing_staging_manifest_is_409_and_mods_untouched(
        self, client: TestClient, fake_queue: _FakeQueue, tmp_path: Path
    ) -> None:
        cid, local = self._stage_missing_manifest(tmp_path)
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": "About/About.xml", "action": "overwrite"}]},
        )
        assert resp.status_code == 409
        body = resp.json()
        assert body["error"] == "ConflictError"
        assert "rwmod-manifest" in body["detail"]
        assert local.read_bytes() == b"LOCAL"
        assert fake_queue.calls == []
        assert get_pending_conflict(cid) is not None

    def test_missing_staged_file_is_409_and_no_partial_overwrite(
        self, client: TestClient, fake_queue: _FakeQueue, tmp_path: Path
    ) -> None:
        staging = tmp_path / "staging" / "default" / "3540066516"
        (staging / "A").mkdir(parents=True, exist_ok=True)
        (staging / "A" / "one.txt").write_bytes(b"NEW-ONE")
        manifest = {
            "workshop_id": "3540066516",
            "manifest_id": "m-1",
            "files": [
                {"path": "A/one.txt", "size": 7, "sha1": "h", "chunks": []},
                {"path": "B/two.txt", "size": 7, "sha1": "h", "chunks": []},
            ],
        }
        (staging / ".rwmod-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        target = tmp_path / "Mods" / "Some Mod"
        (target / "A").mkdir(parents=True, exist_ok=True)
        (target / "B").mkdir(parents=True, exist_ok=True)
        (target / "A" / "one.txt").write_bytes(b"OLD-ONE")
        (target / "B" / "two.txt").write_bytes(b"OLD-TWO")
        cid = create_pending_conflict(
            "default", "3540066516", "Some Mod", str(staging), "m-1", FILES_TWO
        )
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": f["path"], "action": "overwrite"} for f in FILES_TWO]},
        )
        assert resp.status_code == 409
        body = resp.json()
        assert body["error"] == "ConflictError"
        assert "B/two.txt" in body["detail"]
        assert (target / "A" / "one.txt").read_bytes() == b"OLD-ONE"
        assert (target / "B" / "two.txt").read_bytes() == b"OLD-TWO"
        assert fake_queue.calls == []
        assert get_pending_conflict(cid) is not None

    def test_deleted_instance_is_404(
        self, client: TestClient, fake_queue: _FakeQueue, tmp_path: Path
    ) -> None:
        staging = tmp_path / "staging" / "ghost" / "3540066516"
        staging.mkdir(parents=True, exist_ok=True)
        manifest = {
            "workshop_id": "3540066516",
            "manifest_id": "m-1",
            "files": [{"path": "About/About.xml", "size": 5, "sha1": "h", "chunks": []}],
        }
        (staging / "About").mkdir(parents=True, exist_ok=True)
        (staging / "About" / "About.xml").write_bytes(b"NEW")
        (staging / ".rwmod-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        cid = create_pending_conflict(
            "ghost",
            "3540066516",
            "Some Mod",
            str(staging),
            "m-1",
            [{"path": "About/About.xml", "reason": "modified", "old_sha1": "o", "new_sha1": "n"}],
        )
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": "About/About.xml", "action": "overwrite"}]},
        )
        assert resp.status_code == 404
        body = resp.json()
        assert body["error"] == "ModNotFoundError"
        assert "ghost" in body["detail"]
        assert fake_queue.calls == []
        assert get_pending_conflict(cid) is not None
        assert not (tmp_path / "Mods" / "Some Mod").exists()

    def test_engine_value_error_is_409_not_500(
        self, client: TestClient, fake_queue: _FakeQueue, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cid = _make_conflict()

        def bad(row: dict, decisions: list[dict[str, str]]) -> int:
            raise ValueError("暂存文件缺失: x")

        monkeypatch.setattr(conflicts_router, "_resolve_conflict", bad)
        resp = client.post(
            f"/api/conflicts/{cid}/resolve",
            json={"decisions": [{"path": f["path"], "action": "keep"} for f in FILES_TWO]},
        )
        assert resp.status_code == 409
        body = resp.json()
        assert body["error"] == "ConflictError"
        assert "暂存文件缺失" in body["detail"]
        assert fake_queue.calls == []
        assert get_pending_conflict(cid) is not None
