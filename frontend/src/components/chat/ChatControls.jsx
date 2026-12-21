import MarkdownMessage from '../MarkdownMessage';
import { TaskListBlock } from './ChatCards';
import { answerSections } from '../../utils/answerSections';
import './ChatControls.css';

const variant = 'Formuliere deine letzte Antwort als alternative Variante.';

export function HistoryFilter({ history: h }) {
  return <div className="conversation-filter">
    <input type="search" aria-label="Titel und Nachrichten durchsuchen" maxLength={160}
      placeholder="Titel und Nachrichten" value={h.query} onChange={e => h.setQuery(e.target.value)} />
    <button type="button" aria-pressed={h.archive} onClick={() => h.setArchive(!h.archive)}>
      {h.archive ? '← Chats' : 'Archiv'}
    </button>
    {h.status && <small role="status">{h.status}</small>}
  </div>;
}

export function SessionButtons({ history: h, id }) {
  const pinned = h.flags[id]?.pin;
  return <div className="conversation-actions" onClick={e => e.stopPropagation()}>
    <button type="button" aria-pressed={!!pinned} onClick={() => h.toggle(id, 'pin')}>
      {pinned ? 'Ablösen' : 'Anheften'}
    </button>
    <button type="button" onClick={() => h.toggle(id, 'archive')}>
      {h.archive ? 'Zurückholen' : 'Archivieren'}
    </button>
  </div>;
}

export function JumpToEnd({ scroll }) {
  return scroll.away && <div className="conversation-jump">
    <button type="button" onClick={scroll.follow}>↓ Zum Ende</button>
  </div>;
}

export function Answer({ content, sessionId, collapse }) {
  if (!collapse || !content || content.length < 1500)
    return <MarkdownMessage content={content} sessionId={sessionId} />;
  return answerSections(content).map(({ label, body }, i) =>
    <details key={i} open className="conversation-section">
      <summary>{label}</summary>
      <MarkdownMessage content={body} sessionId={sessionId} />
    </details>);
}

export function Checklist({ msg, toggle }) {
  if (!msg.tasks?.length) return null;
  return <>
    <TaskListBlock tasks={msg.tasks} onToggle={typeof msg.id === 'number' && !msg.taskSaving && msg.persisted !== false
      ? (item, done) => toggle(msg.id, item, done) : undefined} />
    {msg.taskSaving && <small role="status">Speichere …</small>}
    {msg.taskError && <small role="alert">{msg.taskError}</small>}
  </>;
}

export function MessageActions({ messages, index, busy, draft, edit, input, send, sessionId }) {
  const msg = messages[index];
  const previous = messages[index - 1];
  const original = messages[index - 2];
  const last = index === messages.length - 1;
  function prepare(text) {
    const warning = draft && draft !== text ? 'Aktuellen Entwurf ersetzen? ' : '';
    if (!window.confirm(warning + 'Text als neue Nachricht übernehmen? Frühere Aktionen bleiben bestehen und können beim Senden erneut ausgeführt werden. Anhänge bitte neu auswählen.')) return;
    edit(text);
    input.current?.focus();
  }
  if (msg.role === 'user' && msg.content) return <div className="conversation-actions">
    <button disabled={busy} title="Text als neue Nachricht bearbeiten" onClick={() => prepare(msg.content)}>
      Bearbeiten
    </button>
  </div>;
  if (msg.role !== 'assistant' || msg.isVisionResponse) return null;
  const saved = msg.persisted ?? (typeof msg.id === 'number' ? true : null);
  const retry = msg.failure || saved === false;
  const followup = previous?.content === variant || previous?.content === 'Setze deine Antwort fort.';
  return <>
    {previous?.content === variant && original?.role === 'assistant' && msg.content &&
      <details className="conversation-section">
        <summary>Vorige Fassung vergleichen</summary>
        <MarkdownMessage content={original.content} sessionId={sessionId} />
      </details>}
    {msg.failure && <div role="alert">{msg.failure}</div>}
    <div className="conversation-actions">
      {saved === null && msg.failure && <small>Speicherstatus unbekannt</small>}
      {saved !== null && <small role="status">{saved ? '✓ Gespeichert' : '⚠ Nicht gespeichert'}</small>}
      {retry && !followup && previous?.role === 'user' &&
        <button disabled={busy} title="Text vor dem erneuten Senden prüfen" onClick={() => prepare(previous.content)}>
          Erneut versuchen
        </button>}
      {last && (saved || (msg.failure && msg.promptId && msg.content?.length <= 65536)) && msg.content && <>
        {saved && <button disabled={busy} onClick={() => send(null, variant)}>Neue Variante</button>}
        <button disabled={busy} onClick={() => send(null, 'Setze deine Antwort fort.')}>Fortsetzen</button>
      </>}
    </div>
  </>;
}
