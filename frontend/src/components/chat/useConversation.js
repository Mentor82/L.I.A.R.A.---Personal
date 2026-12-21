import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { searchChatHistory, updateMessageTaskItem } from '../../services/chatService';

function read(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}

function save(key, value) {
  try {
    if (value === '') localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(value));
  } catch { /* Private browsing or quota exceeded. Keep the in-memory copy. */ }
}

export function useConversation(owner, id, sessions, setSessions) {
  const prefix = 'liara.chat.' + owner + '.';
  const key = prefix + 'draft.' + (id ?? 'new');
  const [drafts, setDrafts] = useState({});
  const message = drafts[key] ?? read(key, '');
  const revisions = useRef(new Map());
  const setMessage = value => {
    revisions.current.set(key, Symbol());
    save(key, value);
    setDrafts(prev => ({ ...prev, [key]: value }));
  };
  // Hide the sent revision while streaming. Keep its durable copy until
  // confirmation, and never replace a newer draft after an error.
  function beginSend() {
    const revision = Symbol();
    revisions.current.set(key, revision);
    setDrafts(prev => ({ ...prev, [key]: '' }));
    return confirmed => {
      if (revisions.current.get(key) !== revision) return;
      revisions.current.delete(key);
      if (confirmed) {
        if (read(key, '') === message) save(key, '');
      } else {
        setDrafts(prev => ({ ...prev, [key]: message }));
      }
    };
  }
  useEffect(() => {
    if (id) save('liara_active_session', id);
  }, [id]);

  const [flags, setFlags] = useState(() => read(prefix + 'flags', {}));
  function toggle(sessionId, field) {
    const current = flags[sessionId];
    const next = { ...flags, [sessionId]: { ...current, [field]: !current?.[field] } };
    save(prefix + 'flags', next);
    setFlags(next);
  }
  function forget(sessionId) {
    const draftKey = prefix + 'draft.' + sessionId;
    revisions.current.delete(draftKey);
    save(draftKey, '');
    setDrafts(prev => ({ ...prev, [draftKey]: '' }));
    const next = { ...flags };
    delete next[sessionId];
    save(prefix + 'flags', next);
    setFlags(next);
  }

  const [query, setQuery] = useState('');
  const [archive, setArchive] = useState(false);
  const [result, setResult] = useState({});
  const term = query.trim().toLowerCase();
  useEffect(() => {
    if (!term) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const ids = await searchChatHistory(term, controller.signal);
        if (!controller.signal.aborted) setResult({ term, hits: new Set(ids) });
      } catch {
        if (!controller.signal.aborted) setResult({ term, error: true });
      }
    }, 300);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [term]);
  const visible = sessions.filter(s =>
    !!flags[s.id]?.archive === archive &&
    (!term || s.title?.toLowerCase().includes(term) ||
      (result.term === term && result.hits?.has(s.id)) ||
      s.messages?.some(m => m.content?.toLowerCase().includes(term)))
  ).sort((a,b) => Number(!!flags[b.id]?.pin) - Number(!!flags[a.id]?.pin));
  const status = !term ? '' : result.term !== term ? 'Suche …'
    : result.error ? 'Suche nur in geladenen Chats möglich' : visible.length + ' Treffer';
  const history = { query, setQuery, archive, setArchive, flags, toggle, visible, status };

  const pending = useRef(new Set());
  async function handleTaskToggle(messageId, itemId, done) {
    // The server updates the entire list, so serialize changes per message.
    if (pending.current.has(messageId)) return;
    pending.current.add(messageId);
    const apply = (checked, taskError, taskSaving = false) => setSessions(prev => prev.map(s => s.id !== id ? s : {
      ...s, messages: s.messages.map(m => m.id !== messageId ? m : {
        ...m, taskError, taskSaving, tasks: m.tasks.map(t => t.id === itemId ? { ...t, done: checked } : t)
      })
    }));
    apply(done, null, true);
    try {
      await updateMessageTaskItem(messageId, itemId, done);
      apply(done, null);
    }
    catch { apply(!done, 'Änderung nicht gespeichert. Bitte erneut versuchen.'); }
    finally { pending.current.delete(messageId); }
  }
  return { message, setMessage, beginSend, history, handleTaskToggle, forget };
}

export function useReadingPosition(id, messages) {
  const feed = useRef(null);
  const following = useRef(true);
  const [away, setAway] = useState(false);
  const [search, setSearch] = useState(null);
  const handled = useRef(null);
  function find(session, query) {
    setSearch(query.trim() ? { session, term: query.trim().toLowerCase() } : null);
  }
  function follow() {
    following.current = true;
    setAway(false);
    if (feed.current) feed.current.scrollTop = feed.current.scrollHeight;
  }
  useLayoutEffect(() => {
    following.current = true;
    const el = feed.current;
    const observer = new ResizeObserver(() => {
      if (following.current) {
        el.scrollTop = el.scrollHeight;
        setAway(false);
      }
    });
    observer.observe(el);
    const resize = () => { if (following.current) el.scrollTop = el.scrollHeight; };
    el.addEventListener('load', resize, true);
    return () => { observer.disconnect(); el.removeEventListener('load', resize, true); };
  }, [id]);
  useLayoutEffect(() => {
    if (search?.session === id && handled.current !== search && messages.length) {
      handled.current = search;
      const index = messages.findIndex(m => m.content?.toLowerCase().includes(search.term));
      const match = feed.current.querySelector('[data-turn="' + index + '"]');
      if (match) {
        match.scrollIntoView({ block: 'start' });
        const el = feed.current;
        following.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
        match.animate([{ outline: '2px solid #47c9d8' }, { outline: '2px solid transparent' }], 1800);
        return;
      }
    }
    if (following.current) feed.current.scrollTop = feed.current.scrollHeight;
  }, [messages, id, search]);
  function onScroll({ currentTarget: el }) {
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
    setAway(!following.current);
  }
  return { find, feedProps: { ref: feed, onScroll }, away, follow };
}
