import test from 'node:test';
import assert from 'node:assert/strict';
import { calendarRange, eventsForDay } from './calendarDays.js';

const night = { start_time: '2026-12-23T23:30', end_time: '2026-12-24T01:00' };

test('overnight segments preserve edit times and fit the daily timeline', () => {
  const [first] = eventsForDay([night], new Date(2026, 11, 23, 18));
  const [next] = eventsForDay([night], new Date(2026, 11, 24));
  assert.deepEqual([first.displayStart, first.displayEnd], ['23:30', '24:00']);
  assert.deepEqual(first.position, { top: '1410px', height: '30px' });
  assert.deepEqual([next.displayStart, next.displayEnd], ['00:00', '01:00']);
  assert.deepEqual(next.position, { top: '0px', height: '60px' });
  assert.equal(next.start_time, night.start_time);
  assert.equal(first.end_time, night.end_time);
});

test('midnight end is exclusive and all intervening days are covered', () => {
  const spanning = { start_time: '2026-03-28T15:00', end_time: '2026-03-30T00:00' };
  const [full] = eventsForDay([spanning], new Date(2026, 2, 29));
  assert.equal(full.position.height, '1440px');
  assert.deepEqual(eventsForDay([spanning], new Date(2026, 2, 30)), []);
});

test('same-day events stay sorted and short entries fit before midnight', () => {
  const short = { start_time: '2026-12-23T23:55', end_time: '2026-12-23T23:59' };
  const result = eventsForDay([short, night], new Date(2026, 11, 23));
  assert.deepEqual(result.map(e => e.displayStart), ['23:30', '23:55']);
  assert.equal(result[1].position.height, '5px');
});

test('queries cover the selected local day, Monday week and six-week grid', () => {
  const date = new Date(2026, 11, 20, 17, 30);
  assert.deepEqual(calendarRange(date, 'day'), {
    start_date: '2026-12-20T00:00', end_date: '2026-12-20T23:59',
  });
  assert.deepEqual(calendarRange(date, 'week'), {
    start_date: '2026-12-14T00:00', end_date: '2026-12-20T23:59',
  });
  assert.deepEqual(calendarRange(date, 'month'), {
    start_date: '2026-11-30T00:00', end_date: '2027-01-10T23:59',
  });
  assert.equal(date.getHours(), 17);
});
