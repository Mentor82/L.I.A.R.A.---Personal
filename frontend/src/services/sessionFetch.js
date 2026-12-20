// Refresh tokens rotate on use. A second use invalidates the server session.
function session() {
  const user = localStorage.getItem('liara_user');
  return {
    id: user ? JSON.parse(user)?.id : null,
    access: localStorage.getItem('liara_token'),
    refresh: localStorage.getItem('liara_refresh_token'),
  };
}

function unchanged(a, b) {
  return a.id === b.id && a.access === b.access && a.refresh === b.refresh;
}

function alreadyRenewed(previous, current) {
  return previous.id != null && previous.id === current.id && !!current.access &&
    current.access !== previous.access;
}

function requireLogin(previous) {
  if (!previous.access || !unchanged(previous, session())) return false;
  for (const key of ['liara_token', 'liara_refresh_token', 'liara_user']) {
    localStorage.removeItem(key);
  }
  window.location.reload();
  return false;
}

async function rotate(previous) {
  // A different tab may have completed the refresh while we waited for the lock.
  const current = session();
  if (!unchanged(previous, current)) return alreadyRenewed(previous, current);
  if (!previous.refresh) return requireLogin(previous);

  const response = await fetch('/api/auth/refresh', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: previous.refresh }),
  });
  if (!response.ok) {
    if ([401, 403].includes(response.status)) return requireLogin(previous);
    return false;
  }

  const data = await response.json();
  if (!unchanged(previous, session())) return false;
  if (typeof data.access_token !== 'string' || !data.access_token ||
      typeof data.refresh_token !== 'string' || !data.refresh_token ||
      previous.id == null || data.user?.id !== previous.id) return false;
  localStorage.setItem('liara_refresh_token', data.refresh_token);
  localStorage.setItem('liara_token', data.access_token);
  localStorage.setItem('liara_user', JSON.stringify(data.user));
  return true;
}

let pending;
function renew(previous) {
  if (pending && unchanged(previous, pending.session)) return pending.promise;
  const entry = { session: previous };
  const run = () => rotate(previous);
  entry.promise = Promise.resolve().then(() =>
    globalThis.navigator?.locks ? navigator.locks.request('liara-session-refresh', run) : run()
  ).catch(() => false).finally(() => {
    if (pending === entry) pending = undefined;
  });
  pending = entry;
  return entry.promise;
}

export function refreshAccessToken() {
  return renew(session());
}

// Only replay a request once, before a response body or SSE stream is consumed.
export async function sessionFetch(url, options = {}) {
  const original = session();
  const send = access => {
    const headers = new Headers(options.headers);
    if (access) headers.set('Authorization', 'Bearer ' + access);
    else headers.delete('Authorization');
    return fetch(url, { ...options, headers });
  };
  const response = await send(original.access);
  if (response.status !== 401 || !original.access || url.includes('/auth/')) return response;
  if (options.signal?.aborted || !await renew(original)) return response;
  const current = session();
  if (current.id !== original.id || !current.access) return response;
  return send(current.access);
}
