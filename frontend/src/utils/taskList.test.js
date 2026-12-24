import test from 'node:test';
import assert from 'node:assert/strict';
import { loadTasks, visibleTasks, taskList, withList } from './taskList.js';

test('completed view overrides hidden completed preference, overdue rows survive', () => {
  const open = { completed: false, due_date: '2020-01-01' };
  const done = { completed: true };
  const tasks = [done, open];
  assert.deepEqual(visibleTasks(tasks, 'completed', true), [done]);
  for (const filter of ['pending', 'today', 'week']) {
    assert.deepEqual(visibleTasks(tasks, filter, false), [open]);
  }
  assert.deepEqual(visibleTasks(tasks, 'all', true), [open]);
  assert.deepEqual(visibleTasks(tasks, 'all', false), tasks);
});

test('changing lists preserves custom tags and recognizes chat spelling', () => {
  const tags = ['Urkunde', 'arbeit', 'intern'];
  assert.equal(taskList(tags), 'Arbeit');
  assert.deepEqual(withList(tags, 'Privat'), ['Privat', 'Urkunde', 'intern']);
  assert.equal(taskList([]), 'Allgemein');
});

test('all pages load with the selected filter and cancellation signal', async () => {
  const { signal } = new AbortController();
  const api = { getAll: async (params, options) => {
    assert.equal(params.completed, false);
    assert.equal(options.signal, signal);
    const length = Math.min(501 - params.offset, params.limit);
    return { tasks: Array.from({ length }, (_, i) => params.offset + i), total: 501 };
  } };
  const rows = await loadTasks(api, 'pending', signal);
  assert.equal(rows.length, 501);
  assert.equal(rows.at(-1), 500);
});
