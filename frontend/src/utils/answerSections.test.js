import assert from 'node:assert/strict';
import test from 'node:test';
import { answerSections } from './answerSections.js';
import { replyTarget } from './streamReply.js';

test('headings, including adjacent headings, remain visible outside code', () => {
  const block = '~~~bash\n# comment\n~~~';
  const parts = answerSections('Hallo\n## A\n### B\n' + block + '\n## C\nText');
  assert.deepEqual(parts.map(p => p.label), ['Antwort', 'A', 'B', 'C']);
  assert.equal(parts[2].body, block);
  assert.equal(parts[3].body, 'Text');
});

test('open code fence keeps Markdown headings intact', () => {
  const text = '\x60\x60\x60\x60\n\x60\x60\x60\n# Beispiel';
  assert.deepEqual(answerSections(text), [{ label: 'Antwort', body: text }]);
});

test('followup refers to the stored id or the visible partial text', () => {
  assert.deepEqual(replyTarget({ id: 22, content: 'abc' }), { reply_to_id: 22 });
  assert.deepEqual(replyTarget({ id: 'temporary', content: 'abc', promptId: 7 }), { partial_reply: 'abc', reply_prompt_id: 7 });
});
