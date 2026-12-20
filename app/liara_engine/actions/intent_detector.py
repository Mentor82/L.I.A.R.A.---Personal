"""
Intent Detection & Action Execution
Erkennt User-Intents und führt Aktionen aus (Calendar, Tasks, Notes)
"""

import re
from datetime import datetime
from typing import Dict, Optional

from .note_intent import note_details, note_intent, REMINDER
from .task_intent import task_details, task_intent
from .event_time import parse_event_time, without_schedule


class IntentDetector:
    """Erkennt Intents aus Chat-Nachrichten"""
    
    # Muster für verschiedene Intents (Reihenfolge wichtig!)
    #
    # Every keyword alternative gets a LEADING \b only (not a trailing one) -
    # confirmed live that a plain trailing \b breaks legitimate inflected
    # forms ("Aufgaben" doesn't end where the stem "aufgabe" does, so
    # \baufgabe\b never matches it - only \baufgabe does, since nothing
    # requires the match to end at a word boundary). The leading \b alone
    # already fixes the actual bug: "Checkliste" no longer false-matches the
    # bare "liste" alternative (no boundary between "Check" and "liste",
    # both word chars) and "update_task_checklist" (a tool name) no longer
    # false-matches "task" (surrounded by "_", also a word char) - both
    # were hijacking messages that were never asking to list/create a task.
    PATTERNS = {
        # List/Show Intents (müssen ZUERST geprüft werden)
        'list_events': [
            r'\b(?:zeig|show|liste|anzeig).*\b(?:termin|meeting|event|kalender)',
            r'\b(?:welche|was für|meine).*\b(?:termin|meeting|event)',
            r'\b(?:termin|event|kalender).*\b(?:liste|übersicht|anzeig)',
            r'(?:was\s+steht\s+(?:heute|morgen|an))',
        ],
        # Create Events (Termine & zeitgebundene Erinnerungen)
        'create_event': [
            r'^\s*(?:bitte\s+)?erinnere?\s+mich\b.*?\bin\s+\d+\s*(?:stunden?|std|minuten?|min)\b',
            r'\b(?:erstell|mach|hinzufüg|neu|trag|plan|setz).*\b(?:termin|meeting|event|besprechung|kalender)',
            r'\b(?:termin|meeting|besprechung|event).*(?:morgen|übermorgen|heute|nächste|um\s+\d+|\d+:\d+|\d+\s*uhr)',
            r'\b(?:erinner|remind).*\b(?:mich|me).*(?:morgen|übermorgen|heute|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|um\s+\d+|\d+:\d+|\d+\s*uhr|am\s+\d+)',
        ],
    }
    
    def detect(self, message: str) -> Optional[str]:
        """
        Erkennt den Intent aus einer Nachricht
        
        Returns:
            Intent-Name oder None
        """
        task = task_intent(message)
        if task:
            return task
        note = note_intent(message)
        reminder = REMINDER.match(message.strip())
        if reminder and not note:
            return None
        if note and not reminder:
            return note
        message_lower = message.lower()
        
        # Prüfe jeden Intent
        for intent, patterns in self.PATTERNS.items():
            # Mindestens 1 Pattern muss matchen
            if any(re.search(pattern, message_lower) for pattern in patterns):
                return intent
        
        return note

    @staticmethod
    def is_image_request(message: str, intent: Optional[str]) -> bool:
        """A generic create/show verb alone does not request an image."""
        if intent:
            return False
        return bool(re.search(
            r"\b(?:zeichne|male?|visualisiere?|draw|paint)\b|"
            r"\b(?:bild|bilder|foto|illustration|grafik|picture|image|photo)\b",
            message, re.I,
        )) and bool(re.search(
            r"\b(?:zeichne|male|mal mir|visualisiere?|draw|paint|erstelle?|generiere?|"
            r"zeige?|mache?|create|generate|show)\b", message, re.I,
        ))

    def extract_event_details(self, message: str) -> Dict:
        """Extrahiert Event-Details aus Nachricht"""
        details = {
            'title': None,
            'description': message,
            'start_time': None,
            'end_time': None,
            'location': None,
            'event_type': 'meeting'
        }
        
        # Event-Type ZUERST bestimmen (wird für Titel-Fallback gebraucht)
        if re.search(r'(?:privat|personal|familie)', message, re.IGNORECASE):
            details['event_type'] = 'private'
        elif re.search(r'(?:meeting|besprechung|firma|büro|raum)', message, re.IGNORECASE):
            details['event_type'] = 'meeting'
        else:
            details['event_type'] = 'other'
        
        # Extrahiere Location
        # Spezifische Patterns zuerst, dann generisch
        location = None
        
        # Pattern 1: Raumnummern (höchste Priorität)
        raum_match = re.search(r'(?:raum|zimmer|room)\s+(\d+[a-z]?)', message, re.IGNORECASE)
        if raum_match:
            location = f"Raum {raum_match.group(1)}"
        
        # Pattern 2: Firma/Büro
        if not location:
            firma_match = re.search(r'(?:in|bei)\s+(?:der\s+)?(firma|büro|arbeitsplatz|office)', message, re.IGNORECASE)
            if firma_match:
                loc_raw = firma_match.group(1).lower()
                if 'firm' in loc_raw:
                    location = 'Firma'
                elif 'büro' in loc_raw or 'office' in loc_raw:
                    location = 'Büro'
                else:
                    location = loc_raw.capitalize()
        
        # Pattern 3: Generische Orte (nur wenn kein Zeit-Keyword)
        if not location:
            gen_match = re.search(r'(?:\b(?:in|bei|at)|@)\s+([A-Za-zäöüß]+)', message, re.IGNORECASE)
            if gen_match:
                loc_candidate = gen_match.group(1)
                # Filtere Zeit- und Trigger-Keywords
                exclude_keywords = ['morgen', 'heute', 'übermorgen', 'der', 'die', 'das', 'termin', 'meeting', 'nächste', 'woche']
                if loc_candidate.lower() not in exclude_keywords:
                    location = loc_candidate
        
        details['location'] = location
        
        # Extrahiere Titel mit intelligenten Mustern
        title = None
        
        subject = without_schedule(message)
        # Pattern 1: Expliziter Titel mit Anführungszeichen
        quoted_match = re.search(r'["\']([^"\']+)["\']', message)
        if quoted_match:
            title = quoted_match.group(1).strip()
        
        # Pattern 2: Kontext-basierte Erkennung
        if not title:
            # "Meeting" oder "Termin" oder "Erinnere mich an" + Kontext
            context_patterns = [
                r'(?:erinner|remind).*?(?:an|at)\s+([a-zA-ZäöüÄÖÜß\s]+?)(?:\s+um|\s+morgen|\s+heute|\s+in|$)',
                r'(?:meeting|termin|besprechung|treffen)\s+(?:mit\s+)?([a-zA-ZäöüÄÖÜß\s]+?)(?:\s+um|\s+morgen|\s+heute|\s+in|$)',
                r'(?:meeting|termin)\s+([^um]+?)(?:\s+um|\s+morgen|$)'
            ]
            
            for pattern in context_patterns:
                match = re.search(pattern, subject, re.IGNORECASE)
                if match:
                    candidate = match.group(1).strip()
                    # Filtere Trigger-Wörter und Zeit-Keywords raus
                    time_keywords = ['morgen', 'heute', 'übermorgen', 'nächste', 'woche']
                    if candidate and len(candidate) > 2 and candidate.lower() not in ['der', 'die', 'das', 'in', 'bei', 'den', 'dem', 'für', 'am'] + time_keywords:
                        title = candidate
                        break
        
        # Pattern 3: Raum/Ort in Titel integrieren
        if not title and details['location']:
            title = f"Meeting {details['location']}"
        
        # Pattern 4: Generischer Fallback
        if not title:
            # Entferne Trigger-Wörter und Zeit-Angaben
            cleaned = re.sub(
                r"\b(?:erstelle?|mache?|neu(?:en|er|es)?|add|hinzufügen|einen?|termin|meeting|event|"
                r"besprechung|erinnere?\s+mich(?:\s+an)?|erinnerung)\b", " ", subject, flags=re.IGNORECASE
            )
            cleaned = " ".join(cleaned.split()).strip(" :,-")

            # Auch Location aus Titel filtern wenn vorhanden
            if details['location']:
                cleaned = cleaned.replace(details['location'], '').strip()
            
            if cleaned and len(cleaned) > 2:
                title = cleaned[:50]
            else:
                # Wenn nichts übrig: Default basierend auf Event-Type
                if details['event_type'] == 'meeting':
                    title = "Meeting"
                else:
                    title = "Termin"
        
        details['title'] = title
        
        # Extrahiere Zeitangaben
        time_info = self._extract_time(message)
        if time_info:
            details['start_time'] = time_info['start']
            details['end_time'] = time_info['end']
        
        return details
    
    def extract_task_details(self, message: str) -> Dict:
        return task_details(message, datetime.now())

    def extract_note_details(self, message: str) -> Dict:
        return note_details(message)

    def _extract_time(self, message: str) -> Optional[Dict]:
        try:
            start, end = parse_event_time(message, datetime.now())
        except (ValueError, OverflowError):
            return None
        return {"start": start.isoformat(), "end": end.isoformat()}


# Singleton
_detector = None

def get_intent_detector() -> IntentDetector:
    """Get or create intent detector"""
    global _detector
    if _detector is None:
        _detector = IntentDetector()
    return _detector
