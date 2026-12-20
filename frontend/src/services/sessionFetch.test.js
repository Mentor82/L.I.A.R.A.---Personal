import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { sessionFetch, refreshAccessToken } from './sessionFetch.js';
import { apiFetch, calendarAPI } from './api.js';
import { streamChatSSE } from './sseClient.js';

const response = (data, status = 200) => Response.json(data, { status });
const renewed = () => response({ user: { id: 1 }, access_token: 'fresh', refresh_token: 'next' });
let store, reloads;

beforeEach(() => {
  reloads = 0;
  store = new Map([
    ['liara_token', 'old'], ['liara_refresh_token', 'original'], ['liara_user', '{"id":1}'],
  ]);
  globalThis.localStorage = {
    getItem: key => store.get(key) ?? null,
    setItem: (key, value) => store.set(key, value),
    removeItem: key => store.delete(key),
  };
  globalThis.window = { location: { reload: () => reloads++ } };
});

test('parallel API and SSE requests share one rotation and preserve custom headers', async () => {
  const turnIds = [];
  let rotations = 0;
  globalThis.fetch = async (url, options) => {
    if (url === '/api/chat/stream') turnIds.push(JSON.parse(options.body).turn_id);
    if (url === '/api/auth/refresh') {
      rotations++;
      assert.equal(JSON.parse(options.body).refresh_token, 'original');
      return renewed();
    }
    if (options.headers.get('Authorization') === 'Bearer old') return response({}, 401);
    assert.equal(options.headers.get('Authorization'), 'Bearer fresh');
    if (url === '/api/chat/stream') return new Response('data: {"type":"done"}\n\n');
    assert.equal(options.headers.get('X-Test'), 'yes');
    return response({ ok: true });
  };
  const events = [];
  const results = await Promise.all([
    ...Array.from({ length: 12 }, () => apiFetch('/notes', { headers: { 'X-Test': 'yes' } })),
    streamChatSSE('/api/chat/stream', {}, { onEvent: event => events.push(event.type) }),
  ]);
  assert.equal(rotations, 1);
  assert.equal(results.filter(result => result?.ok).length, 12);
  assert.deepEqual(events, ['done']);
  assert.match(turnIds[0], /^[0-9a-f-]{36}$/);
  assert.deepEqual(turnIds, [turnIds[0], turnIds[0]]);
  assert.equal(store.get('liara_refresh_token'), 'next');
});

test('late 401 uses the token already refreshed by a different request', async () => {
  let release, rotations = 0;
  globalThis.fetch = async (url, options) => {
    if (url === '/api/auth/refresh') { rotations++; return renewed(); }
    if (options.headers.get('Authorization') === 'Bearer fresh') return response({});
    return new Promise(resolve => { release = resolve; });
  };
  const slow = sessionFetch('/api/notes');
  await refreshAccessToken();
  release(response({}, 401));
  assert.equal((await slow).status, 200);
  assert.equal(rotations, 1);
});

test('logout or account switch while refreshing cannot restore the old session', async () => {
  globalThis.fetch = async () => {
    store.clear();
    store.set('liara_user', '{"id":2}');
    return renewed();
  };
  assert.equal(await refreshAccessToken(), false);
  assert.equal(store.get('liara_token'), undefined);
  assert.equal(store.get('liara_user'), '{"id":2}');
});

test('a failed retry does not log the user out or retry twice', async () => {
  let calls = 0;
  globalThis.fetch = async url => {
    if (url === '/api/auth/refresh') return renewed();
    return ++calls === 1 ? response({}, 401) : response({ detail: 'denied' }, 403);
  };
  await assert.rejects(apiFetch('/admin/config'), /denied/);
  assert.equal(calls, 2);
  assert.equal(reloads, 0);
});

test('temporary errors keep credentials, rejected refresh clears the session once', async () => {
  globalThis.fetch = async () => response({}, 503);
  assert.equal(await refreshAccessToken(), false);
  assert.equal(store.get('liara_token'), 'old');
  globalThis.fetch = async () => response({}, 401);
  await Promise.all([refreshAccessToken(), refreshAccessToken()]);
  assert.equal(reloads, 1);
  assert.equal(store.size, 0);
});

test('a missing refresh token does not cache a failed promise across logins', async () => {
  store.clear();
  assert.equal(await refreshAccessToken(), false);
  store.set('liara_user', '{"id":1}');
  store.set('liara_refresh_token', 'new-login');
  globalThis.fetch = async () => renewed();
  assert.equal(await refreshAccessToken(), true);
});

test('switching calendar views cancels the previous request without refreshing the session', async () => {
  const controller = new AbortController();
  const calls = [];
  globalThis.fetch = async (url, { signal }) => {
    calls.push(url);
    assert.equal(signal, controller.signal);
    controller.abort();
    return response({}, 401);
  };
  await assert.rejects(calendarAPI.getAll({ limit: 500 }, { signal: controller.signal }), /401/);
  assert.deepEqual(calls, ['/api/calendar/?limit=500']);
  assert.equal(reloads, 0);
});

test('chat rejects EOF without a terminal event and preserves an explicit retry ID', async () => {
  const turn = crypto.randomUUID();
  globalThis.fetch = async (_, options) => {
    assert.equal(JSON.parse(options.body).turn_id, turn);
    return new Response('data: {"type":"content","text":"Teilantwort"}\n\n');
  };
  await assert.rejects(streamChatSSE('/api/chat/stream', { turn_id: turn }), /Abschluss/);
});

test('one chat completion survives repeated terminal frames and retains the stored ID', async () => {
  const content = { type: 'content', text: 'Worauf beziehst du dich damit?' };
  const done = { type: 'done' };
  const saved = { type: 'persisted', success: true, message_id: 42 };
  globalThis.fetch = async () => new Response(
    [content, done, content, done, saved].map(e => `data: ${JSON.stringify(e)}\n\n`).join('')
  );
  const events = [];
  await streamChatSSE('/api/chat/stream', { message: '😡' }, { onEvent: e => events.push(e) });
  assert.deepEqual(events, [content, done, saved]);
});
