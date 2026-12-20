const moods = {
  neutral: 'Ausgewogen', energetic: 'Energisch', calm: 'Ruhig',
  supportive: 'Unterstützend', focused: 'Konzentriert', playful: 'Verspielt',
};

const interactions = {
  request_calm: 'Ruhe gewünscht', request_factual: 'Sachlichkeit gewünscht',
  neutral: 'Sachlicher Austausch', task_completed: 'Aufgabe abgeschlossen',
  stressed_user: 'Hinweis auf Belastung', casual_chat: 'Lockeres Gespräch',
  work_focused: 'Arbeitsauftrag', seeking_help: 'Bitte um Hilfe',
  not_addressed: 'Ärger ohne Bezug zu LIARA', unclear_emoji: 'Emoji mit unklarem Bezug',
  backup_feedback: 'Rückfrage zum Backup-Vorschlag',
  mail_hint: 'Hinweis auf Post', ambiguous_feedback: 'Mehrdeutige Rückmeldung',
  build_feedback: 'Rückmeldung zum Buildfehler', request_pause: 'Gesprächspause gewünscht',
  reported_emotion: 'Gefühl einer anderen Person',
  assistant_feelings: 'Frage zu LIARAs Gefühlen oder Antwortstil',
  qualified_feedback: 'Zurückhaltende Bewertung',
  incident_context: 'Hinweis auf Datenverlust', playful_reply: 'Neckerei nach einem Scherz',
  positive_feedback: 'Positives Feedback', negative_feedback: 'Kritisches Feedback',
};

export const moodLabel = mood => moods[mood] ?? 'Unbekannt';
export const interactionLabel = type => interactions[type] ?? 'Keine Angabe';
