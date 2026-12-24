"""Ollama streamed downloads, shared across Gunicorn workers."""
from collections import deque
from datetime import datetime, timezone
import json
import logging
import math
import time
from uuid import uuid4

import asyncio
import httpx

logger = logging.getLogger(__name__)

# Claim an idle key, or publish only while we still own this download.
_UPDATE = """
local old = redis.call('GET', KEYS[1])
if ARGV[1] == '' then
    if old then
        local state = cjson.decode(old).status
        if state == 'in_progress' or state == 'deleting' then return 0 end
    end
elseif not old or cjson.decode(old).job_id ~= ARGV[1] then
    return 0
end
if ARGV[1] ~= '' then
    local prev = cjson.decode(old)
    if prev.status ~= 'in_progress' and prev.status ~= 'deleting' then return 0 end
    if prev.cancel_requested then
        local next_job = cjson.decode(ARGV[2])
        if next_job.status == 'in_progress' then return 2 end
        if next_job.status == 'cancelled' and prev.cancel_us then
            local t = redis.call('TIME')
            next_job.cancel_latency_ms = (t[1]*1000000 + t[2] - prev.cancel_us)/1000
            redis.call('SET', KEYS[1], cjson.encode(next_job), 'EX', ARGV[3])
            return 1
        end
    end
end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""


_CANCEL = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local job = cjson.decode(raw)
if job.job_id ~= ARGV[1] or job.status ~= 'in_progress' or job.verifying then return 0 end
if job.cancel_requested then return 1 end
local t = redis.call('TIME')
job.cancel_us = t[1]*1000000 + t[2]
job.cancel_requested = true
redis.call('LPUSH', KEYS[2], 'stop')
redis.call('EXPIRE', KEYS[2], 300)
redis.call('SET', KEYS[1], cjson.encode(job), 'KEEPTTL')
return 1
"""


def _signal(job_id):
    return "liara:ollama:stop:" + job_id


def request_cancel(name, job_id):
    return bool(_client().eval(_CANCEL, 2, _key(name), _signal(job_id), job_id))


def _wait_signal(name, job_id):
    # A queued signal survives a click before the worker starts listening.
    if _client().blpop(_signal(job_id), timeout=1):
        return True
    current = get_status(name)
    return not current or current["job_id"] != job_id or current.get("cancel_requested", False)


async def _watch(name, job_id):
    while not await asyncio.to_thread(_wait_signal, name, job_id):
        pass


def claim_delete(name):
    job = dict(job_id=uuid4().hex, status="deleting", message="Modell wird gelöscht …")
    return job if _save(name, job, claim=True) else None


def finish_delete(name, job, success):
    job.update(status="deleted" if success else "failed",
               message="Modell gelöscht." if success else "Löschen fehlgeschlagen.")
    _save(name, job)


def _client():
    from services.redis_service import get_redis_service
    return get_redis_service().client


def _key(name):
    name = name.lower().removeprefix("registry.ollama.ai/").removeprefix("library/")
    if ":" not in name.split("/")[-1]:
        name += ":latest"
    return "liara:ollama:pull:" + name


def same_model(left, right):
    return _key(left) == _key(right)


def get_status(name):
    raw = _client().get(_key(name))
    return json.loads(raw) if raw else None


def _save(name, data, claim=False):
    ttl = 300 if data["status"] in ("in_progress", "deleting") else 3600
    return _client().eval(_UPDATE, 1, _key(name), "" if claim else data["job_id"],
                          json.dumps(data), ttl)


def start(name):
    data = dict(job_id=uuid4().hex, started_at=datetime.now(timezone.utc).isoformat(),
                status="in_progress", progress=0, message="Download wird vorbereitet …",
                completed_bytes=0, total_bytes=0, bytes_per_second=0, eta_seconds=None)
    return data if _save(name, data, claim=True) else None


async def updates(lines):
    layers = {}
    samples = deque()
    total = 0
    async for line in lines:
        if not line:
            continue
        event = json.loads(line)
        if event.get("error"):
            raise ValueError("Ollama pull failed")
        phase = event["status"]
        if phase == "success":
            yield dict(status="completed", progress=100, message="Download abgeschlossen",
                       completed_at=datetime.now(timezone.utc).isoformat(), completed_bytes=total,
                       bytes_per_second=0, eta_seconds=0)
            return
        digest = event.get("digest")
        if not digest:
            if phase.startswith(("verifying", "writing", "removing")):
                # Ollama may omit the last per-layer sample before verification.
                yield dict(verifying=True, message="Modell wird geprüft und gespeichert …", completed_bytes=total,
                           bytes_per_second=0, eta_seconds=None)
            continue
        size, done = layers.get(digest, (0, 0))
        size = max(size, event.get("total", 0))
        if not size:
            continue
        layers[digest] = size, min(size, max(done, event.get("completed", 0)))
        total = sum(v[0] for v in layers.values())
        completed = sum(v[1] for v in layers.values())
        now = time.monotonic()
        samples.append((now, completed))
        while len(samples) > 1 and samples[0][0] < now - 4:
            samples.popleft()
        elapsed = now - samples[0][0]
        speed = round((completed - samples[0][1]) / elapsed) if elapsed >= 0.3 else 0
        remaining = total - completed
        yield dict(message="Download läuft", progress=min(99, completed * 100 // total),
                   completed_bytes=completed, total_bytes=total, bytes_per_second=speed,
                   eta_seconds=math.ceil(remaining / speed) if speed and remaining else None)
    raise ValueError("Incomplete Ollama stream")


async def _transfer(name, data):
    last = 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5), trust_env=False) as client:
        async with client.stream("POST", "http://127.0.0.1:11434/api/pull",
                                 json={"model": name, "stream": True}) as response:
            response.raise_for_status()
            async for update in updates(response.aiter_lines()):
                now = time.monotonic()
                changed = update["message"] != data["message"]
                data.update(update)
                if data["status"] == "completed":
                    return
                if changed or now - last >= 0.1:
                    if await asyncio.to_thread(_save, name, data.copy()) != 1:
                        return
                    last = now


async def execute_pull(name, data):
    # A separate listener can interrupt even a blocked HTTP read. Publish the
    # terminal state only after the HTTP context has released the connection.
    try:
        transfer = asyncio.create_task(_transfer(name, data))
        watcher = asyncio.create_task(_watch(name, data["job_id"]))
        try:
            done, _ = await asyncio.wait((transfer, watcher), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in (transfer, watcher):
                if not task.done():
                    task.cancel()
            await asyncio.gather(transfer, watcher, return_exceptions=True)
        if data["status"] != "completed":
            data.update(status="cancelled", message="Download abgebrochen",
                        bytes_per_second=0, eta_seconds=None)
    except Exception:
        logger.exception("Ollama download failed for %s", name)
        data.update(status="failed", message="Download fehlgeschlagen. Bitte erneut versuchen.",
                    bytes_per_second=0, eta_seconds=None)
    await asyncio.to_thread(_save, name, data)
