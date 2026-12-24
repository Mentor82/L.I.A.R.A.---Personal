// Persist task choices only; legacy model IDs cannot be used by Personal's key.
export const DEFAULT_CHAT_TASK = 'task:tool';
// Personal liara-v2, matching services.cluster_info.CHAT_TASKS (OS #242).
const CHAT_TASKS = new Set([
  'task:tool', 'task:fast', 'task:json', 'task:code', 'task:reason',
  'task:translate', 'task:judge', 'task:private', 'task:summarize',
]);
export const FALLBACK_CHAT_TASKS = [
  { name: DEFAULT_CHAT_TASK, recommended: true, speed: 'Werkzeuge & Chat' },
  { name: 'task:fast', recommended: false, speed: 'Schnell' },
];

export function normalizeChatTask(value) {
  return CHAT_TASKS.has(value) ? value : DEFAULT_CHAT_TASK;
}

export function chatTaskOptions(models) {
  const seen = new Set();
  const tasks = (Array.isArray(models) ? models : []).filter(m => {
    if (!CHAT_TASKS.has(m?.name) || seen.has(m.name)) return false;
    seen.add(m.name);
    return true;
  });
  return tasks.length ? tasks : FALLBACK_CHAT_TASKS;
}

export function modelDisplayName(model) {
  return model.startsWith('task:') ? model : model.split(':')[0];
}

export const selectOptimalModel = (text) => {
  const lower = text.toLowerCase();

  // Entscheidungsmatrix
  const matrix = {
    // Komplexe Aufgaben → task:tool
    complex: [
      'erkläre', 'explain', 'schreibe', 'write', 'code', 'funktion', 'function',
      'programmier', 'develop', 'erstelle eine', 'create a', 'implementier',
      'analyse', 'analyze', 'vergleiche', 'compare', 'zusammenfass', 'summarize',
      'übersetze', 'translate', 'berechne', 'calculate', 'löse', 'solve'
    ],

    // Schnelle Antworten → task:fast
    quick: [
      'hallo', 'hi', 'hey', 'guten tag', 'wie geht', 'danke', 'thanks',
      'ok', 'okay', 'ja', 'yes', 'nein', 'no', 'was ist', 'what is',
      'kurz', 'quick', 'einfach', 'simple'
    ],

    // Code-Generierung → task:tool
    code: [
      'javascript', 'python', 'php', 'html', 'css', 'sql', 'bash',
      'react', 'vue', 'django', 'flask', 'laravel', 'node',
      'class', 'def ', 'function', 'const ', 'let ', 'var '
    ]
  };

  // Prüfe Code-Keywords (höchste Priorität)
  if (matrix.code.some(kw => lower.includes(kw))) {
    return 'task:tool';
  }

  // Prüfe komplexe Aufgaben
  if (matrix.complex.some(kw => lower.includes(kw))) {
    return 'task:tool';
  }

  // Prüfe schnelle Anfragen
  if (matrix.quick.some(kw => lower.includes(kw))) {
    return 'task:fast';
  }

  // Länge als Fallback-Kriterium
  // Kurze Messages (<20 Wörter) → schnelles Model
  // Lange Messages (>20 Wörter) → großes Model
  const wordCount = text.split(/\s+/).length;
  return wordCount < 20 ? 'task:fast' : 'task:tool';
};
