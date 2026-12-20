"""
Live Sentiment Analysis für Liara - Echtzeit-Stimmungserkennung.

Analysiert User-Input während der Eingabe und erkennt emotionale Zustände.
Version: 1.0
"""

from enum import Enum
from typing import Dict
from datetime import datetime
import re

from liara_engine.nlp.short_cues import CUE_HINTS, reported_agreement, short_cue


class SentimentCategory(str, Enum):
    """Sentiment-Kategorien für User-Input."""
    VERY_POSITIVE = "very_positive"      # 😊 Sehr positiv (Freude, Begeisterung)
    POSITIVE = "positive"                # 🙂 Positiv (Zufrieden, gut gelaunt)
    NEUTRAL = "neutral"                  # 😐 Neutral (sachlich, neutral)
    NEGATIVE = "negative"                # 😔 Negativ (unzufrieden, frustriert)
    VERY_NEGATIVE = "very_negative"      # 😢 Sehr negativ (Trauer, Wut)
    ANXIOUS = "anxious"                  # 😰 Ängstlich (Sorge, Stress)
    EXCITED = "excited"                  # 🤩 Aufgeregt (Vorfreude, Energie)
    CONFUSED = "confused"                # 🤔 Verwirrt (Unsicherheit, Fragen)


# Only classify the speaker's own words. In particular, do not interpret a
# quoted error, a code example or the contents of a saved note as feedback.
_PAYLOAD = re.compile(
    r"^(?:bitte\s+)?(?:(?:(?:erstelle?|mache?|lege?|speichere?|schreibe?)\s+"
    r"(?:(?:mir|eine?|einen|neue[nrs]?|angepinnte|bitte)\s+)*)"
    r"(?:notiz|aufgabe|termin|task)\b|(?:notiz|aufgabe|termin|to-?do|task)\s*:|"
    r"neue[rns]?\s+(?:notiz|aufgabe|termin|task)\b|notiere?\b|merke?\s+dir\b)", re.I)
_QUOTED = re.compile(r'(?s)```.*?```|`[^`\n]*`|"[^"\n]*"|„[^“\n]*“|“[^”\n]*”|»[^«\n]*«|https?://\S+')
_DENIED = re.compile(
    r"\b(?:kein(?:e[nrms]?)?|nicht|ohne)\s+(?:(?:mehr|so|wirklich|sehr|sonderlich)\s+){0,3}"
    r"(?:stress|gestresst|überfordert|traurig|deprimiert|nervös|wütend|panik|angst|sorgen?|"
    r"problem[e]?|fehler|hilfe|unterstützung|verwirrt|fertig|erledigt|geschafft|abgeschlossen|"
    r"schlecht|schlimm|schwierig|verzweifelt|glücklich|begeistert|aufgeregt|sauer|genervt|frustriert|unglücklich|erschöpft)\b", re.I)


def speaker_text(text: str) -> str:
    text = text.strip()
    if _PAYLOAD.match(text):
        return ""
    if agreement := reported_agreement(text):
        return agreement
    text = _QUOTED.sub(" ", text)
    text = re.sub(r"(?m)^\s*>[^\n]*", " ", text)
    text = re.sub(r"\b(?:kein(?:e[nrms]?)?|ohne)\s+(?:zeit)?druck\b", " ", text, flags=re.I)
    text = re.sub(r"\bnicht,?\s+dass ich (?:begeistert|glücklich|traurig) wäre\b", " ", text, flags=re.I)
    text = re.sub(r"\b(?:du bist|bist du|er ist|sie ist|ist (?:er|sie)|"
                  r"(?:mein[e]?|dein[e]?|der|die)\s+\w+\s+ist)\s+"
                  r"(?:(?:doch|auch|bestimmt|so|sehr|heute|jetzt)\s+){0,4}"
                  r"(?:traurig|wütend|gestresst|überfordert|glücklich|genervt|sauer)\b", " ", text, flags=re.I)
    return _DENIED.sub(" ", text).strip()


class EmotionMarkers:
    """Emotionale Marker und Schlüsselwörter für Sentiment-Detection."""
    
    # Sehr positive Emotionen
    VERY_POSITIVE = {
        'keywords': [
            'super', 'fantastisch', 'genial', 'perfekt', 'wunderbar',
            'ausgezeichnet', 'hervorragend', 'begeistert', 'glücklich',
            'großartig', 'amazing', 'awesome', 'love', 'brilliant', 'excellent'
        ],
        'patterns': [
            r'😍|🥰|😊|🤗|🎉|✨|💖',  # Emojis
            r'\b(sehr|mega|ultra|echt)\s+(gut|toll|super|cool)\b'
        ],
        'score': 1.0
    }
    
    # Positive Emotionen
    POSITIVE = {
        'keywords': [
            'gut', 'schön', 'toll', 'nice', 'cool', 'danke', 'thanks',
            'freue', 'gefreut', 'gefällt', 'mag', 'gerne', 'hilfreich',
            'prima', 'okay', 'like', 'good'
        ],
        'patterns': [
            r'🙂|😀|👍|👌|✅',
            r'\b(?:das|es|jetzt|wieder)\s+(?:funktioniert|klappt|passt)\b',
            r'\b(ganz|ziemlich)\s+(gut|ok|nice)\b'
        ],
        'score': 0.6
    }
    
    # Sehr negative Emotionen
    VERY_NEGATIVE = {
        'keywords': [
            'hasse', 'schrecklich', 'furchtbar', 'katastrophe', 'wütend', 'sauer', 'unglücklich',
            'verzweifelt', 'traurig', 'deprimiert', 'awful', 'terrible',
            'hate', 'horrible', 'worst', 'disaster', 'miserable'
        ],
        'patterns': [
            r'😭|😡|😢|💔|😠|🤬',
            r'\b(total|völlig|komplett)\s+(schlecht|mies|katastrophal)\b',
            r'\b(nie|niemals)\s+(wieder|mehr)\b'
        ],
        'score': -1.0
    }
    
    # Negative Emotionen
    NEGATIVE = {
        'keywords': [
            'schlecht', 'nicht gut', 'nervt', 'ärgerlich',
            'frustrierend', 'schwierig', 'kompliziert', 'bad', 'wrong',
            'annoying', 'difficult', 'frustrating',
            'unzufrieden', 'misslungen'
        ],
        'patterns': [
            r'😞|😕|😐|👎',
            r'\bnicht\s+(?:(?:mehr|so|wirklich|besonders)\s+){0,2}(?:gut|toll|schön|ok|hilfreich|super|perfekt)\b',
            r'\b(?:funktioniert|klappt|geht|passt|gefällt)(?:\s+(?:mir|leider|immer|noch|so|einfach|das)){0,4}\s+nicht\b(?!\s+nur)',
            r'\b(?:enttäuscht|frustriert|genervt|falsch|mist)\b',
            r'\b(?:das|die antwort|du)\s+(?:warst?|ist|bist)\s+nicht\s+(?:richtig|korrekt)\b',
            r'\bkeine?\s+(?:gute[rns]?|hilfreiche[rns]?)\s+(?:antwort|lösung|idee|vorschlag)\b',
            r'\bnicht (?:mehr )?(?:zufrieden|einverstanden)\b'
        ],
        'score': -0.6
    }
    
    # Ängstlich/Gestresst
    ANXIOUS = {
        'keywords': [
            'stress', 'gestresst', 'überfordert', 'angst', 'sorge', 'nervös', 'unsicher', 'besorgt',
            'panik', 'zeitdruck', 'überwältigt', 'anxious', 'worried',
            'nervous', 'scared', 'afraid', 'overwhelmed', 'pressure'
        ],
        'patterns': [
            r'😰|😨|😱|😓',
            r'\b(zu viel|zu wenig)\s+(zeit|energie|kraft)\b',
            r'\b(?:ich stehe unter druck|mir ist (?:das |alles )?zu viel|ich schaffe (?:das|es) nicht)\b',
            r'\bich bin (?:total|völlig|komplett|fix und) fertig\b',
            r'\b(?:erschöpft|überlastet|ausgebrannt)\b'
        ],
        'score': -0.4
    }
    
    # Aufgeregt/Enthusiastisch
    EXCITED = {
        'keywords': [
            'aufgeregt', 'gespannt', 'vorfreude', 'kann kaum warten',
            'excited', 'eager', 'cant wait', 'looking forward'
        ],
        'patterns': [
            r'🤩|😃|🎊|🔥',
            r'\b(so|sehr)\s+gespannt\b',
            r'\bfreue\s+mich\s+(sehr|total|mega)\b'
        ],
        'score': 0.8
    }
    
    # Verwirrt/Unsicher
    CONFUSED = {
        'keywords': [
            'verwirrt', 'verstehe nicht', 'unklar', 'weiß nicht',
            'confused', 'dont understand', 'not sure', 'unclear', 'huh',
            'was meinst du', 'wie geht das'
        ],
        'patterns': [
            r'🤔|😕|❓',
            r'\b(?:ich )?verstehe (?:das |es )?nicht\b',
            r'\?\?+',  # Mehrfache Fragezeichen
            r'\baber\s+(wie|was|warum)\b',
            r'\bkeine?\s+(?:ahnung|plan)\b'
        ],
        'score': 0.0
    }


_ANGER_ONLY = re.compile(r"(?=.*[😡😠🤬])[\s😡😠🤬!?.,…\ufe0f]+", re.S)
_NOT_ADDRESSED = re.compile(
    r"\bich bin\s+(?:(?:gerade|heute|echt|wirklich|total|sehr|ziemlich|so)\s+){0,3}"
    r"(?:genervt|frustriert|sauer|wütend|enttäuscht)\b"
    r"[\s,.!–—-]+(?:(?:aber|nur|doch)\s+)?(?:nicht|keineswegs)\s+"
    r"(?:von|auf|wegen|über|mit)\s+(?:dir|dich)\b(?!\s+(?:allein|selbst|persönlich))"
    r"|\bich bin\s+nicht\s+(?:von dir|auf dich|wegen dir|über dich)\s+"
    r"(?:genervt|frustriert|sauer|wütend|enttäuscht)\b", re.I)

UNCLEAR_EMOJI_PROMPT = (
    "Anlass und Adressat des Emojis sind unklar. Antworte ausschließlich mit einer "
    "kurzen, offenen Frage zum Bezug des Emojis, etwa „Worauf beziehst du dich damit?“ "
    "Keine Einleitung, keine Aussage oder Vermutung über Gefühle, keine Aktion."
)
NOT_ADDRESSED_PROMPT = (
    "Antworte ruhig und respektvoll. Der geäußerte Ärger richtet sich ausdrücklich "
    "nicht gegen dich. Vermeide Rechtfertigungen und bleib beim Anliegen."
)


def tone_signal(text: str) -> str | None:
    """Classify a cue in already filtered speaker text, without guessing its cause."""
    if _ANGER_ONLY.fullmatch(text):
        return "unclear_emoji"
    if _NOT_ADDRESSED.search(text):
        return "not_addressed"
    return None


class SentimentAnalyzer:
    """
    Live Sentiment Analyzer.
    
    Analysiert User-Input in Echtzeit und erkennt emotionale Zustände.
    """
    
    def __init__(self):
        """Initialisiere Sentiment Analyzer."""
        self.emotion_markers = EmotionMarkers()
    
    def analyze_sentiment(self, text: str) -> Dict:
        """
        Analysiere Sentiment eines Textes.
        
        Args:
            text: User-Input Text
            
        Returns:
            Dict mit Sentiment-Info:
            - category: SentimentCategory
            - score: Sentiment-Score (-1.0 bis 1.0)
            - confidence: Confidence-Level (0.0-1.0)
            - indicators: Gefundene Indikatoren
            - emotion_intensity: Intensität (0.0-1.0)
        """
        if cue := short_cue(text or ''):
            return {**self._neutral_response(), 'signal': cue}
        text = speaker_text(text or '')
        if not text:
            return self._neutral_response()
        
        text_lower = text.lower()
        # A conflicting cue is not reliable praise; keep the draft unlabelled.
        if ("🙄" in text or "🤦" in text) and re.search(r"\b(?:super|toll|großartig|perfekt)\b", text_lower):
            return self._neutral_response()
        
        # Sammle Scores von allen Kategorien
        category_scores = {
            SentimentCategory.VERY_POSITIVE: self._calculate_category_score(
                text_lower, text, self.emotion_markers.VERY_POSITIVE
            ),
            SentimentCategory.POSITIVE: self._calculate_category_score(
                text_lower, text, self.emotion_markers.POSITIVE
            ),
            SentimentCategory.VERY_NEGATIVE: self._calculate_category_score(
                text_lower, text, self.emotion_markers.VERY_NEGATIVE
            ),
            SentimentCategory.NEGATIVE: self._calculate_category_score(
                text_lower, text, self.emotion_markers.NEGATIVE
            ),
            SentimentCategory.ANXIOUS: self._calculate_category_score(
                text_lower, text, self.emotion_markers.ANXIOUS
            ),
            SentimentCategory.EXCITED: self._calculate_category_score(
                text_lower, text, self.emotion_markers.EXCITED
            ),
            SentimentCategory.CONFUSED: self._calculate_category_score(
                text_lower, text, self.emotion_markers.CONFUSED
            )
        }
        
        # Punctuation alone is not sentiment. Explicit complaints override
        # politeness ("Danke, aber das klappt nicht") and decorative emojis.
        negative = category_scores[SentimentCategory.NEGATIVE]
        anxious = category_scores[SentimentCategory.ANXIOUS]
        if category_scores[SentimentCategory.VERY_NEGATIVE]['total_score']:
            category = SentimentCategory.VERY_NEGATIVE
        elif anxious['total_score'] > 0:
            category = SentimentCategory.ANXIOUS
        elif negative['total_score'] > 0:
            category = SentimentCategory.NEGATIVE
        else:
            category = max(category_scores, key=lambda key: category_scores[key]['total_score'])
        category_data = category_scores[category]
        if category in (SentimentCategory.POSITIVE, SentimentCategory.VERY_POSITIVE) and text.endswith("?"):
            return self._neutral_response()
        if not category_data['total_score']:
            return self._neutral_response()

        sentiment_score = category_data['intensity']
        if category in (SentimentCategory.NEGATIVE, SentimentCategory.VERY_NEGATIVE, SentimentCategory.ANXIOUS):
            sentiment_score *= -1
        elif category == SentimentCategory.CONFUSED:
            sentiment_score = 0.0

        return {
            'category': category.value,
            'signal': tone_signal(text),
            'score': round(sentiment_score, 2),
            'confidence': round(category_data['confidence'], 2),
            'indicators': category_data['found_indicators'],
            'emotion_intensity': round(category_data['intensity'], 2),
            'timestamp': datetime.now().isoformat()
        }
    
    def _calculate_category_score(
        self,
        text_lower: str,
        text_original: str,
        marker_config: Dict
    ) -> Dict:
        """Berechne Score für eine Kategorie."""
        found_indicators = []
        keyword_matches = 0
        pattern_matches = 0
        
        # Keyword-Matching
        for keyword in marker_config['keywords']:
            if re.search(r'(?<!\w)' + re.escape(keyword) + r'(?!\w)', text_lower):
                keyword_matches += 1
                found_indicators.append(keyword)
        
        # Pattern-Matching
        for pattern in marker_config['patterns']:
            if re.search(pattern, text_original, re.IGNORECASE):
                pattern_matches += 1
                found_indicators.append(f"pattern:{pattern[:20]}")
        
        # Gesamtscore
        total_matches = keyword_matches + (pattern_matches * 1.5)  # Patterns wiegen mehr
        
        # Normalisierter Score (0.0-1.0)
        normalized_score = min(1.0, total_matches / 3)  # Max 3 Matches für 100%
        
        # Confidence basierend auf Anzahl Indikatoren
        confidence = min(1.0, len(found_indicators) / 2)  # 2+ Indikatoren = 100% Confidence
        
        # Intensität (wie stark ist die Emotion?)
        # Confusion has no polarity but can still be a strong signal.
        intensity = normalized_score * (abs(marker_config['score']) or 0.6)
        
        return {
            'total_score': intensity,
            'confidence': confidence,
            'found_indicators': found_indicators[:3],  # Max 3 zeigen
            'intensity': intensity
        }
    
    def _neutral_response(self) -> Dict:
        """Standard-Response für neutralen Sentiment."""
        return {
            'category': SentimentCategory.NEUTRAL.value,
            'score': 0.0,
            'confidence': 0.0,
            'indicators': [],
            'emotion_intensity': 0.0,
            'timestamp': datetime.now().isoformat()
        }
    
    def get_recommended_mood(self, sentiment_result: Dict) -> str:
        """
        Empfehle passenden Mood basierend auf Sentiment.
        
        Args:
            sentiment_result: Ergebnis von analyze_sentiment()
            
        Returns:
            Empfohlener MoodState (als String)
        """
        if sentiment_result.get('signal') == 'request_pause':
            return 'calm'
        if sentiment_result.get('signal') == 'unclear_emoji':
            return 'neutral'
        if sentiment_result.get('signal') == 'not_addressed':
            return 'calm'
        category = sentiment_result['category']
        
        mood_mapping = {
            SentimentCategory.VERY_POSITIVE.value: 'energetic',
            SentimentCategory.POSITIVE.value: 'energetic',
            SentimentCategory.NEUTRAL.value: 'neutral',
            SentimentCategory.NEGATIVE.value: 'calm',
            SentimentCategory.VERY_NEGATIVE.value: 'supportive',
            SentimentCategory.ANXIOUS.value: 'supportive',
            SentimentCategory.EXCITED.value: 'energetic',
            SentimentCategory.CONFUSED.value: 'supportive'
        }
        
        return mood_mapping.get(category, 'neutral')
    
    def get_response_modifier(self, sentiment_result: Dict) -> str:
        """
        Generiere Response-Modifier für System-Prompt.
        
        Args:
            sentiment_result: Ergebnis von analyze_sentiment()
            
        Returns:
            Modifier-String für System-Prompt
        """
        if sentiment_result.get("signal") in CUE_HINTS:
            return CUE_HINTS[sentiment_result["signal"]]
        if sentiment_result.get("signal") == "unclear_emoji":
            return UNCLEAR_EMOJI_PROMPT
        if sentiment_result.get("signal") == "not_addressed":
            return NOT_ADDRESSED_PROMPT
        return {
            "very_positive": "Antworte motivierend und freundlich.",
            "positive": "Bleibe freundlich und positiv.",
            "negative": "Antworte ruhig, geduldig und lösungsorientiert.",
            "very_negative": "Reagiere einfühlsam und biete konkrete Hilfe an.",
            "anxious": "Gehe ruhig und strukturiert vor.",
            "excited": "Greife Begeisterung auf, soweit sie zum Anliegen passt.",
            "confused": "Erkläre die nächsten Schritte klar und verständlich.",
        }.get(sentiment_result["category"], "Antworte ausgewogen und aufmerksam.")


# Singleton-Instanz
_sentiment_analyzer_instance = None


def get_sentiment_analyzer() -> SentimentAnalyzer:
    """Hole Sentiment Analyzer Singleton."""
    global _sentiment_analyzer_instance
    if _sentiment_analyzer_instance is None:
        _sentiment_analyzer_instance = SentimentAnalyzer()
    return _sentiment_analyzer_instance
