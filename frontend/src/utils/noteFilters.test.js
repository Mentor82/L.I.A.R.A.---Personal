import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mergeNoteTags, loadNotes, buildCategoryTree, filterNotesByCategory } from './noteFilters.js';

const notes = [
  { title: 'A', category: 'Work/Chat' },
  { title: 'Z', category: 'Work', is_pinned: true },
  { title: 'B', category: 'Workspace' },
  { title: 'C', category: 'Work/Chat', is_archived: true },
];
const filters = { selectedCategory: 'Work', searchQuery: '', sortBy: 'title-asc' };

test('category tree deduplicates nested folders', () => {
  const tree = buildCategoryTree(notes);
  assert.deepEqual(tree.map(node => node.path), ['Work', 'Workspace']);
  assert.deepEqual(tree[0].children.map(node => node.path), ['Work/Chat']);
});

test('filter respects path boundaries, keeps pinned notes first and preserves input order', () => {
  const result = filterNotesByCategory(notes, filters);
  assert.deepEqual(result.map(note => note.title), ['Z', 'A']);
  assert.deepEqual(notes.map(note => note.title), ['A', 'Z', 'B', 'C']);
});

test('archive and pinned filters combine with the selected category', () => {
  assert.deepEqual(filterNotesByCategory(notes, { ...filters, showArchivedOnly: true }), [notes[3]]);
  assert.deepEqual(filterNotesByCategory(notes, { ...filters, showPinnedOnly: true }), [notes[1]]);
});

test('save includes a pending tag once, independent of case', () => {
  assert.deepEqual(mergeNoteTags([' Büro ', 'Arbeit'], '#büro'), ['Büro', 'Arbeit']);
  assert.deepEqual(mergeNoteTags([], ' #Projekt-X '), ['Projekt-X']);
});

test('hashtag search matches full tags only', () => {
  const items = [{ tags: ['Chat', 'Test'] }, { tags: ['Tester'] }];
  assert.deepEqual(filterNotesByCategory(items, { ...filters, selectedCategory: 'all', searchQuery: '#test' }), [items[0]]);
});

test('fetch all notes even when server caps page size', async () => {
  const pages = [];
  const result = await loadNotes(async ({offset}) => {
    pages.push(offset);
    return { total: notes.length, notes: notes.slice(offset, offset + 2) };
  });
  assert.deepEqual(pages, [0, 2]);
  assert.deepEqual(result, notes);
});
