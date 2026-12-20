"""
Integration Tests für den Agent Router von L.I.A.R.A.
"""
import os
import sys
from unittest.mock import MagicMock, patch

# Umgebungsvariablen & Mocks für isolierten Test-Runner
os.environ["LIARA_SECRET_KEY"] = "test_secret_key_for_unit_tests_1234567890abcdef"

if "jose" not in sys.modules:
    mock_jose = MagicMock()
    mock_jose.JWTError = Exception
    sys.modules["jose"] = mock_jose
    sys.modules["jose.jwt"] = mock_jose

if "passlib" not in sys.modules:
    mock_passlib = MagicMock()
    sys.modules["passlib"] = mock_passlib
    sys.modules["passlib.context"] = mock_passlib

if "redis" not in sys.modules:
    try:
        import redis
    except ImportError:
        sys.modules["redis"] = MagicMock()

class InMemoryRedis:
    def __init__(self):
        self.hashes = {}
        self.streams = {}

    def exists(self, key):
        return key in self.hashes or key in self.streams

    def hset(self, key, mapping=None, key_field=None, value=None):
        if key not in self.hashes:
            self.hashes[key] = {}
        if mapping:
            for k, v in mapping.items():
                self.hashes[key][str(k)] = str(v)
        elif key_field is not None and value is not None:
            self.hashes[key][str(key_field)] = str(value)
        return len(self.hashes[key])

    def hget(self, key, field):
        if key not in self.hashes:
            return None
        return self.hashes[key].get(str(field))

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def xadd(self, name, fields):
        pass

    def xrange(self, name, min='-', max='+'):
        return []

    def expire(self, name, time):
        return True


class MockRedisService:
    def __init__(self):
        self.client = InMemoryRedis()


import unittest
from fastapi import FastAPI

from api.routers.agent_router import router as agent_router
from core.dependencies import require_active_user
from core.database import get_db


class MockUser:
    id = 1
    username = "admin"
    role = "admin"
    is_active = True


def mock_require_active_user():
    return MockUser()


import asyncio
from httpx import ASGITransport, AsyncClient


class AsyncBridgeClient:
    def __init__(self, app):
        self.app = app
        self.transport = ASGITransport(app=app)

    def get(self, path, **kwargs):
        async def _do():
            async with AsyncClient(transport=self.transport, base_url="http://testserver") as client:
                return await client.get(path, **kwargs)
        return asyncio.run(_do())

    def post(self, path, **kwargs):
        async def _do():
            async with AsyncClient(transport=self.transport, base_url="http://testserver") as client:
                return await client.post(path, **kwargs)
        return asyncio.run(_do())


class TestAgentRouter(unittest.TestCase):

    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(agent_router)
        self.app.dependency_overrides[require_active_user] = mock_require_active_user
        # Use the registry's built-in profiles without a database or admin overrides.
        self.app.dependency_overrides[get_db] = lambda: None
        self.enterContext(patch("services.agent_task_store.get_redis_service", return_value=MockRedisService()))
        self.client = AsyncBridgeClient(self.app)

    def tearDown(self):
        self.app.dependency_overrides.clear()

    def test_get_agent_types(self):
        res = self.client.get("/agents/types")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        agents = data.get("agents", [])
        self.assertGreaterEqual(len(agents), 2)
        agent_ids = [a["id"] for a in agents]
        self.assertIn("code", agent_ids)
        self.assertIn("research", agent_ids)

    def test_start_agent_task_validation(self):
        # 1. Leerer Task
        res_empty = self.client.post("/agents/run", json={"agent_id": "code", "task": "   "})
        self.assertEqual(res_empty.status_code, 400)

        # 2. Unbekannter Agent-Typ
        res_unknown = self.client.post("/agents/run", json={"agent_id": "non_existing", "task": "Do something"})
        self.assertEqual(res_unknown.status_code, 400)

    @patch("api.routers.agent_router._run_agent_task_worker")
    def test_start_and_get_task(self, worker):
        # Gültigen Task starten
        res = self.client.post("/agents/run", json={"agent_id": "code", "task": "Prüfe Syntax von main.py"})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertIn("task_id", data)
        task_id = data["task_id"]
        worker.assert_awaited_once()
        self.assertEqual(worker.await_args.args[0], task_id)

        # Status abfragen
        res_status = self.client.get(f"/agents/tasks/{task_id}")
        self.assertEqual(res_status.status_code, 200)
        status_data = res_status.json()
        self.assertEqual(status_data["task_id"], task_id)
        self.assertEqual(status_data["agent_id"], "code")


if __name__ == "__main__":
    unittest.main()
