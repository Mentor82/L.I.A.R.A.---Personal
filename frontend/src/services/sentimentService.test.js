import { test } from 'node:test';
import assert from 'node:assert/strict';
import { analyzeSentimentDebounced, formatSentiment } from './sentimentService.js';
import { interactionLabel, moodLabel } from '../utils/moodLabels.js';

test('short drafts support single emojis and distinguish tone from response', async t => {
  globalThis.localStorage = { getItem: () => null };
  t.after(() => { delete globalThis.localStorage; });
  t.mock.method(globalThis, 'fetch', async (_url, options) => {
    assert.equal(JSON.parse(options.body).text, '😢');
    return Response.json({ category: 'very_negative', score: -0.5 });
  });
  const result = await new Promise(resolve => analyzeSentimentDebounced('😢', resolve, 0));
  assert.equal(formatSentiment(result).categoryText, 'Sehr negativ');
  assert.equal(moodLabel('supportive'), 'Unterstützend');
  assert.equal(interactionLabel('request_calm'), 'Ruhe gewünscht');
});

test('obsolete response is ignored even when transport ignores abort', async t => {
  globalThis.localStorage = { getItem: () => null };
  t.after(() => { delete globalThis.localStorage; });
  let cancel;
  let received = false;
  const { promise, resolve } = Promise.withResolvers();
  t.mock.method(globalThis, 'fetch', async (_url, { signal }) => {
    cancel();
    assert.equal(signal.aborted, true);
    resolve();
    return Response.json({ category: 'positive' });
  });
  cancel = analyzeSentimentDebounced('Danke', () => { received = true; }, 0);
  await promise;
  await new Promise(done => setTimeout(done, 0));
  assert.equal(received, false);
});

test('blank, oversized and cancelled drafts never leave the browser', async t => {
  const request = t.mock.method(globalThis, 'fetch', async () => Response.json({}));
  for (const draft of ['  ', 'a'.repeat(5001), 'Danke']) {
    analyzeSentimentDebounced(draft, assert.fail, 0)?.();
  }
  await new Promise(done => setTimeout(done, 10));
  assert.equal(request.mock.callCount(), 0);
});

test('unclear emoji and explicitly unrelated frustration have distinct labels', () => {
  const emoji = formatSentiment({ category: 'very_negative', score: -0.5, signal: 'unclear_emoji' });
  assert.equal(emoji.categoryText, 'Bezug unklar');
  assert.equal(interactionLabel('unclear_emoji'), 'Emoji mit unklarem Bezug');
  const unrelated = formatSentiment({ category: 'negative', score: -0.5, signal: 'not_addressed' });
  assert.equal(unrelated.categoryText, interactionLabel('not_addressed'));
  assert.equal(interactionLabel('incident_context'), 'Hinweis auf Datenverlust');
  assert.equal(interactionLabel('backup_feedback'), 'Rückfrage zum Backup-Vorschlag');
});

test('short cues stay distinct in preview and history', () => {
  assert.equal(interactionLabel('build_feedback'), 'Rückmeldung zum Buildfehler');
  for (const [signal, label] of [
    ['mail_hint', 'Hinweis auf Post'], ['ambiguous_feedback', 'Mehrdeutige Rückmeldung'],
    ['reported_emotion', 'Gefühl einer anderen Person'],
    ['assistant_feelings', 'Frage zu LIARAs Gefühlen oder Antwortstil'],
    ['request_pause', 'Gesprächspause gewünscht'], ['qualified_feedback', 'Zurückhaltende Bewertung'],
  ]) {
    assert.equal(formatSentiment({ category: 'neutral', signal, score: 0 }).categoryText, label);
    assert.equal(interactionLabel(signal), label);
  }
});
