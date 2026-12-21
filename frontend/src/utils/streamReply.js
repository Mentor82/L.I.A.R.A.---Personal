// React may apply several queued events after the final DB ID has arrived.
// Each callback captures its own immutable snapshot and the original stream ID.
export function replyUpdate(sessionId, streamId, snapshot) {
  return sessions => sessions.map(session => {
    if (session.id !== sessionId) return session;
    const matches = message => message.role === 'assistant' &&
      (message.id === streamId || message.id === snapshot.id);
    const index = session.messages.findIndex(matches);
    if (index < 0) return { ...session, messages: [...session.messages, snapshot] };
    const messages = session.messages.slice();
    messages[index] = snapshot;
    // A concurrent history load may already contain the persisted copy.
    if (streamId !== snapshot.id) {
      return { ...session, messages: messages.filter((m, i) => i === index || !matches(m)) };
    }
    return { ...session, messages };
  });
}

export function replyTarget(message) {
  return typeof message.id === 'number'
    ? { reply_to_id: message.id }
    : { partial_reply: message.content, reply_prompt_id: message.promptId };
}

// The server checked both the preceding question and the displayed prefix.
export function syncInterruptedReply(sessionId, reply) {
  return sessions => sessions.map(session => session.id !== sessionId ? session : {
    ...session,
    messages: session.messages.map(m => m.role === 'assistant' && m.promptId === reply.prompt_id
      ? { ...m, id: reply.id, content: reply.content, persisted: true, failure: null }
      : m)
  });
}
