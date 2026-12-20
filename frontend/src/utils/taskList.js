export const taskLists = ['Allgemein', 'Arbeit', 'Privat', 'Urlaub', 'Einkaufen', 'Gesundheit'];

function listName(tag) {
  return taskLists.find(list => list.toLowerCase() === tag.toLowerCase());
}

export function taskList(tags) {
  return (tags || []).map(listName).find(Boolean) || 'Allgemein';
}

export function withList(tags, list) {
  return [list, ...(tags || []).filter(tag => !listName(tag))];
}

export async function loadTasks(api, filter, signal) {
  if (filter === 'today') return (await api.getDaily({ signal })).tasks;
  if (filter === 'week') return (await api.getWeekly({ signal })).tasks;
  const filters = { limit: 500 };
  if (filter === 'pending') filters.completed = false;
  if (filter === 'completed') filters.completed = true;
  const rows = [];
  let total;
  do {
    const data = await api.getAll({ ...filters, offset: rows.length }, { signal });
    if (!data.tasks.length) break;
    rows.push(...data.tasks);
    total = data.total;
  } while (!signal.aborted && rows.length < total);
  return rows;
}

export function visibleTasks(tasks, filter, hideCompleted) {
  if (filter === 'completed') return tasks.filter(task => task.completed);
  if (hideCompleted || filter !== 'all') return tasks.filter(task => !task.completed);
  return [...tasks];
}
