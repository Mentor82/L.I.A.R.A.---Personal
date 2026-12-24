// Use local calendar boundaries, including on 23/25-hour days. The timeline
// still has 24 wall-clock rows. Keep the original timestamps for editing.
function minutes(date) {
  return date.getHours() * 60 + date.getMinutes();
}

function clock(value) {
  return [Math.floor(value / 60), value % 60].map(n => String(n).padStart(2, '0')).join(':');
}

export function eventsForDay(events, date) {
  const start = new Date(date);
  start.setHours(0, 0, 0, 0);
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  const result = [];
  for (const event of events) {
    const from = new Date(event.start_time);
    const to = new Date(event.end_time);
    if (!(from < end && to > start && to > from)) continue;
    const first = from < start ? 0 : minutes(from);
    const last = to >= end ? 1440 : minutes(to);
    result.push({
      ...event,
      displayStart: clock(first),
      displayEnd: clock(last),
      position: {
        top: first + 'px',
        height: Math.min(1440 - first, Math.max(last - first, 20)) + 'px',
      },
    });
  }
  return result.sort((a, b) => a.displayStart.localeCompare(b.displayStart));
}

// Format a Date as "YYYY-MM-DDTHH:MM" using its LOCAL fields, for
// datetime-local inputs. toISOString() converts to UTC first, which
// shifts the displayed time by the timezone offset (e.g. 19:00 CEST
// showed as 17:00) every time an event was edited or a new one created
// by clicking a time slot.
export const toLocalDateTimeInput = (date) => {
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
};

// Get week start (Monday)
export const getWeekStart = (date) => {
  const day = date.getDay();
  const diff = day === 0 ? -6 : 1 - day; // Monday as start
  const weekStart = new Date(date);
  weekStart.setDate(date.getDate() + diff);
  weekStart.setHours(0, 0, 0, 0);
  return weekStart;
};

// Match the calendar grid, including the days from neighboring months.
export function calendarRange(date, view) {
  let start = new Date(date);
  let days = 1;
  if (view === 'week') {
    start = getWeekStart(date);
    days = 7;
  } else if (view === 'month') {
    start = getWeekStart(new Date(date.getFullYear(), date.getMonth(), 1));
    days = 42;
  }
  start.setHours(0, 0, 0, 0);
  const end = new Date(start);
  end.setDate(start.getDate() + days - 1);
  end.setHours(23, 59, 59, 999);
  return { start_date: toLocalDateTimeInput(start), end_date: toLocalDateTimeInput(end) };
}
