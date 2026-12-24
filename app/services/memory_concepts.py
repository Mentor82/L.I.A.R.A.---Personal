"""German concept extraction with a lightweight fallback."""

import logging
import re
from collections import Counter
from typing import List

logger = logging.getLogger(__name__)


# Nouns that are grammatically real concepts (spaCy correctly tags them
# NOUN/PROPN) but carry almost no topic-specific signal - they show up in
# nearly every conversation regardless of subject ("im Jahr...", "diese
# Sache...", "im Moment..."), so their embeddings sit in a generically
# "temporal/generic" region of embedding space that scores misleadingly
# high cosine similarity against almost any other short phrase. Observed
# live: the concept "jahr" (from an old, unrelated space-travel message)
# came back at 0.68 similarity for a completely unrelated "guten Morgen,
# Tagesüberblick" message and got injected into the model's context as if
# it were a relevant memory. Excluded at BOTH extraction (stop creating new
# noise going forward) and retrieval (existing Concept nodes already in the
# graph stay unmatched too) rather than deleting the existing nodes - they
# might still be harmless for other, non-injection purposes (mention
# counts, graph stats).
GENERIC_LOW_SIGNAL_CONCEPTS = {
    'jahr', 'jahre', 'jahren', 'monat', 'monate', 'monaten', 'woche', 'wochen',
    'tag', 'tage', 'tagen', 'zeit', 'zeiten', 'moment', 'momente', 'mal',
    'sache', 'sachen', 'ding', 'dinge', 'teil', 'teile', 'seite', 'seiten',
    'punkt', 'punkte', 'frage', 'fragen', 'antwort', 'antworten', 'art',
    'weise', 'mensch', 'menschen', 'leben', 'welt', 'weg', 'wege',
}


# ============================================================================
# CONCEPT EXTRACTION
# ============================================================================

# Lazy-loaded singleton: spaCy's German model takes a noticeable moment to
# load (~1-2s), so it's loaded once per process, not per call. `parser`/`ner`
# are disabled since concept extraction only needs POS tags + lemmas, not
# dependency trees or named-entity spans - skipping them roughly halves
# per-message processing time.
_nlp_de = None
_nlp_de_unavailable = False


def _get_spacy_nlp():
    global _nlp_de, _nlp_de_unavailable
    if _nlp_de is not None or _nlp_de_unavailable:
        return _nlp_de
    try:
        import spacy
        _nlp_de = spacy.load("de_core_news_sm", disable=["parser", "ner"])
        logger.info("Loaded spaCy de_core_news_sm for concept extraction")
    except Exception as e:
        # Missing model/package shouldn't break chat - degrade to the naive
        # extractor below instead of raising on every single message.
        logger.warning(f"spaCy German model unavailable, falling back to naive concept extraction: {e}")
        _nlp_de_unavailable = True
    return _nlp_de


def extract_concepts(text: str, min_length: int = 4) -> List[str]:
    """
    Extrahiert Konzepte aus Text - echte Substantive/Eigennamen via
    Wortart-Erkennung (spaCy), nicht nur "Wort ist lang genug und kein
    Stoppwort". Die alte längen+Stoppwort-Heuristik hatte kein Konzept von
    Grammatik: 2.-Person-Pronomen, Begrüßungen, Adverbien und konjugierte
    Verbformen landeten genauso als "Concept" im Graph wie echte Substantive,
    weil eine Stoppwortliste jede einzelne Flexionsform separat auflisten
    müsste, um das zu verhindern.

    Args:
        text: Input-Text
        min_length: Minimale Wortlänge (nach Lemmatisierung)

    Returns:
        Liste von Konzepten (lemmatisiert, häufigste zuerst)
    """
    nlp = _get_spacy_nlp()
    if nlp is None:
        return _extract_concepts_naive(text, min_length)

    doc = nlp(text)
    concepts = [
        token.lemma_.lower() for token in doc
        if token.pos_ in ("NOUN", "PROPN")
        and token.is_alpha
        and len(token.lemma_) >= min_length
        and token.lemma_.lower() not in GENERIC_LOW_SIGNAL_CONCEPTS
    ]

    concept_freq = Counter(concepts)
    unique_concepts = list(dict.fromkeys(
        [word for word, _ in concept_freq.most_common()]
    ))

    logger.debug(f"Extracted {len(unique_concepts)} concepts from text (spaCy)")
    return unique_concepts


def _extract_concepts_naive(text: str, min_length: int = 4) -> List[str]:
    """
    Fallback used only when the spaCy German model isn't installed:
    length + a small stopword list, no actual grammar awareness. Kept
    around so a missing model degrades chat quality slightly instead of
    breaking message storage outright.
    """
    stopwords = {
        # Deutsch
        'aber', 'als', 'auch', 'bei', 'bin', 'bis', 'das', 'dass', 'dem', 'den',
        'der', 'des', 'die', 'dies', 'diese', 'diesem', 'diesen', 'dieser', 'dieses',
        'doch', 'ein', 'eine', 'einem', 'einen', 'einer', 'eines', 'für', 'hab', 'habe',
        'haben', 'hat', 'hier', 'ich', 'ihr', 'ihre', 'ihrem', 'ihren', 'ihrer', 'ihres',
        'im', 'in', 'ist', 'kann', 'mein', 'meine', 'meinem', 'meinen', 'meiner', 'meines',
        'mit', 'nicht', 'oder', 'sein', 'seine', 'seinem', 'seinen', 'seiner', 'seines',
        'sich', 'sie', 'sind', 'über', 'und', 'vom', 'von', 'vor', 'war', 'was', 'werden',
        'wie', 'wird', 'wurde', 'wurden', 'zum', 'zur',
        # Englisch
        'a', 'an', 'and', 'are', 'as', 'at', 'be', 'been', 'but', 'by', 'for', 'from',
        'had', 'has', 'have', 'he', 'her', 'here', 'his', 'how', 'i', 'if', 'in', 'is',
        'it', 'its', 'me', 'my', 'of', 'on', 'or', 'our', 'she', 'that', 'the', 'their',
        'them', 'there', 'these', 'they', 'this', 'to', 'was', 'we', 'what', 'when',
        'where', 'which', 'who', 'will', 'with', 'you', 'your'
    }

    text_clean = re.sub(r'[^\w\s]', ' ', text.lower())
    words = text_clean.split()

    concepts = [
        word for word in words
        if len(word) >= min_length
        and word not in stopwords
        and word not in GENERIC_LOW_SIGNAL_CONCEPTS
    ]

    concept_freq = Counter(concepts)
    unique_concepts = list(dict.fromkeys(
        [word for word, _ in concept_freq.most_common()]
    ))

    logger.debug(f"Extracted {len(unique_concepts)} concepts from text (naive fallback)")
    return unique_concepts
