export const buildCategoryTree = (notesList) => {
  const categoryMap = new Map();

  notesList.forEach(note => {
    if (note.category) {
      const parts = note.category.split('/').filter(p => p.trim());
      let path = '';

      parts.forEach((part, index) => {
        const parentPath = path;
        path = path ? `${path}/${part}` : part;

        if (!categoryMap.has(path)) {
          categoryMap.set(path, {
            name: part,
            path: path,
            parent: parentPath || null,
            children: [],
            level: index
          });
        }
      });
    }
  });

  const tree = [];
  categoryMap.forEach((category) => {
    if (category.parent) {
      const parent = categoryMap.get(category.parent);
      if (parent) {
        parent.children.push(category);
      }
    } else {
      tree.push(category);
    }
  });

  return tree;
};

export const filterNotesByCategory = (notes, { selectedCategory, sortBy, showPinnedOnly, showArchivedOnly, searchQuery }) => {
  let filtered = [];

  if (selectedCategory === 'all') {
    filtered = [...notes];
  } else {
    filtered = notes.filter(note => {
      if (!note.category) return false;
      return note.category === selectedCategory ||
             note.category.startsWith(selectedCategory + '/');
    });
  }

  // Apply filters
  if (showPinnedOnly) {
    filtered = filtered.filter(note => note.is_pinned);
  }
  if (showArchivedOnly) {
    filtered = filtered.filter(note => note.is_archived);
  } else {
    // By default, hide archived notes
    filtered = filtered.filter(note => !note.is_archived);
  }

  // Client-side search over title/content/tags - notes are already all
  // loaded via getAll(), so there's no round-trip cost to filtering here
  // rather than hitting the backend's own GET /notes/search.
  const query = searchQuery.trim().toLowerCase();
  if (query) {
    filtered = filtered.filter(note => {
      if (query.startsWith('#') && query.length > 1) {
        return note.tags?.some(tag => tag.toLowerCase() === query.slice(1));
      }
      const titleMatch = (note.title || '').toLowerCase().includes(query);
      const contentMatch = stripHtml(note.content || '').toLowerCase().includes(query);
      const tagMatch = (note.tags || []).some(tag => tag.toLowerCase().includes(query));
      return titleMatch || contentMatch || tagMatch;
    });
  }

  return sortNotes(filtered, sortBy);
};

const sortNotes = (notesList, sortBy) => {
  const sorted = [...notesList];

  // Always put pinned notes first
  sorted.sort((a, b) => {
    if (a.is_pinned && !b.is_pinned) return -1;
    if (!a.is_pinned && b.is_pinned) return 1;

    // Then apply selected sorting
    switch (sortBy) {
      case 'date-desc':
        return new Date(b.updated_at || b.created_at) - new Date(a.updated_at || a.created_at);
      case 'date-asc':
        return new Date(a.updated_at || a.created_at) - new Date(b.updated_at || b.created_at);
      case 'title-asc':
        return (a.title || '').localeCompare(b.title || '');
      case 'category':
        return (a.category || '').localeCompare(b.category || '');
      default:
        return 0;
    }
  });

  return sorted;
};

export const stripHtml = (html) => {
  if (!html) return '';
  const temp = document.createElement('template');
  temp.innerHTML = html.replace(/<(?:br|p|div|li|h[1-6])\b/gi, ' $&');
  const text = temp.content.textContent || '';
  return text.replace(/\s+/g, ' ').trim();
};

export function mergeNoteTags(tags, pending) {
  const values = new Map();
  for (const raw of [...tags, pending]) {
    const tag = raw.trim().replace(/^#+/, '').trim();
    if (tag && !values.has(tag.toLowerCase())) values.set(tag.toLowerCase(), tag);
  }
  return [...values.values()];
}

export async function loadNotes(getPage) {
  const result = [];
  while (true) {
    const page = await getPage({ limit: 500, offset: result.length });
    if (Array.isArray(page)) return page;
    if (!page.notes.length) break;
    result.push(...page.notes);
    if (!page.total || result.length >= page.total) break;
  }
  return result;
}
