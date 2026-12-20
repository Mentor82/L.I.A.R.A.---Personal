import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from services import model_download as download


async def lines(items):
    for item in items:
        yield item


def test_progress_tracks_layers_and_excludes_resumed_bytes(monkeypatch):
    clock = iter([0, 1, 2, 3])
    monkeypatch.setattr(download, "time", type("Clock", (), {"monotonic": lambda: next(clock)}))
    events = [
        dict(status="pulling manifest"),
        dict(status="pulling a", digest="a", total=100, completed=20),
        dict(status="pulling a", digest="a", total=100, completed=60),
        dict(status="pulling a", digest="a", total=100, completed=100),
        dict(status="pulling b", digest="b", total=10, completed=9),
        dict(status="verifying sha256 digest"), dict(status="success")
    ]
    async def collect():
        return [item async for item in download.updates(lines(map(json.dumps, events)))]

    first, second, third, fourth, check, final = asyncio.run(collect())
    assert first["eta_seconds"] is None
    assert second["bytes_per_second"] == 40
    assert second["eta_seconds"] == 1
    assert third["progress"] == 99
    assert fourth["total_bytes"] == 110 and fourth["completed_bytes"] == 109
    assert check["completed_bytes"] == final["completed_bytes"] == 110
    assert check["bytes_per_second"] == 0 and check["eta_seconds"] is None
    assert final["progress"] == 100 and final["status"] == "completed"


@pytest.mark.parametrize("line", [b'{"error":"unknown model"}', b'{"status":"pulling manifest"}', b'bad'])
def test_bad_stream_ends_as_failure(line):
    with patch.object(download.httpx, "AsyncClient") as client, patch.object(download, "_save") as save, \
            patch.object(download, "_watch", idle_watcher):
        client.return_value.__aenter__.return_value = MagicMock()
        response = MagicMock()
        client.return_value.__aenter__.return_value.stream.return_value.__aenter__.return_value = response
        response.aiter_lines.return_value = lines([line])
        data = {"message": "pending", "job_id": "job", "status": "in_progress"}
        asyncio.run(download.execute_pull("test", data))
        save.assert_called_once_with("test", data)
        assert data["status"] == "failed"


async def idle_watcher(name, job_id):
    await asyncio.Event().wait()


@pytest.mark.parametrize("stalled", [False, True])
def test_cancel_closes_stream_before_releasing_job(stalled):
    reading = asyncio.Event()

    async def stream():
        yield b'{"status":"pulling a","digest":"a","total":100,"completed":10}'
        reading.set()
        await asyncio.Event().wait()

    async def signal(name, job_id):
        await reading.wait()

    with patch.object(download.httpx, "AsyncClient") as client, patch.object(download, "_save") as save, \
            patch.object(download, "_watch", signal):
        client.return_value.__aenter__.return_value = MagicMock()
        context = client.return_value.__aenter__.return_value.stream.return_value
        context.__aenter__.return_value = MagicMock()
        context.__aenter__.return_value.aiter_lines.return_value = stream()

        def publish(name, data):
            if data["status"] == "in_progress":
                return 1 if stalled else 2
            context.__aexit__.assert_awaited_once()
            assert data["status"] == "cancelled"
            return 1

        save.side_effect = publish
        data = {"message": "pending", "status": "in_progress", "job_id": "job"}
        asyncio.run(asyncio.wait_for(download.execute_pull("test", data), timeout=2))
        assert data["status"] == "cancelled"
        assert data["progress"] == 10


def test_model_aliases_share_lock():
    assert download.same_model("registry.ollama.ai/library/Test:latest", "test")
    assert not download.same_model("test:135m", "test:360m")
