// Split only at top-level Markdown headings outside fenced code.
export function answerSections(text) {
  const sections = [];
  let label = null, lines = [], fence;
  function flush() {
    if (label || lines.join('').trim()) sections.push({ label: label || 'Antwort', body: lines.join('\n') });
    lines = [];
  }
  for (const line of text.split('\n')) {
    if (fence) {
      if (line.trim().startsWith(fence) && !line.trim().slice(fence.length).replaceAll(fence[0], '')) fence = null;
    } else {
      fence = line.match(/^ {0,3}(\x60{3,}|~{3,})/)?.[1];
      const heading = line.match(/^ {0,3}#{1,6}\s+(.+)/);
      if (heading) {
        flush();
        label = heading[1];
        continue;
      }
    }
    lines.push(line);
  }
  flush();
  return sections.length ? sections : [{ label: 'Antwort', body: text }];
}
