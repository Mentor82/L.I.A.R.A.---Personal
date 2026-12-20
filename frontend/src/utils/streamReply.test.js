import test from 'node:test';
import assert from 'node:assert/strict';
import { replyUpdate } from './streamReply.js';

test('batched tokens, persistence and repeated acknowledgments share one reply', () => {
  const update = patch => replyUpdate(1, 'tmp', { id: 'tmp', role: 'assistant', ...patch });
  const queued = [
    update({ content: '1' }),
    update({ content: '12' }),
    update({ content: '12', id: 77 }),
    update({ content: '12', id: 77 }),
  ];
  const previous = { id: 50, role: 'assistant', content: '12' };
  const initial = [{ id: 1, messages: [previous] }, { id: 2, messages: [] }];
  const result = queued.reduce((state, apply) => apply(state), initial);
  assert.deepEqual(result[0].messages.map(m => m.id), [50, 77]);
  assert.equal(result[1], initial[1]);
  assert.equal(initial[0].messages.length, 1);
});

test('persistence reconciles a concurrently loaded copy by ID only', () => {
  const saved = { id: 77, role: 'assistant', content: '12' };
  const messages = [{ ...saved, id: 'tmp' }, saved];
  const result = replyUpdate(1, 'tmp', saved)([{ id: 1, messages }]);
  assert.deepEqual(result[0].messages, [saved]);
});
