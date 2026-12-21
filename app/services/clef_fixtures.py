"""Synthetic benchmark 2026-12-21. Archived Clef choices, never evidence of a current inference."""
from types import MappingProxyType
from typing import NamedTuple


class Fixture(NamedTuple):
    message: str
    history: tuple[tuple[str, str], ...] | None
    recorded: tuple[str, str, str] | None


CASES = MappingProxyType({
    "A04-historical": Fixture(
        'Wie spät war es damals?',
        (),
        ('yes', 'historical', 'missing'),
    ),
    "A05-original": Fixture(
        'Wie spät ist es und was war unser Treffpunkt?',
        (),
        ('yes', 'both', 'missing'),
    ),
    "A06-present-not-proof": Fixture(
        'Wie spät ist es und was war unser Treffpunkt?',
        (('assistant', 'Wir treffen uns am Bahnhof.'),),
        ('no', 'both', 'sufficient'),
    ),
    "A07-reverse": Fixture(
        'Was war unser Treffpunkt und wie spät ist es?',
        (),
        ('yes', 'both', 'missing'),
    ),
    "A08-sentences": Fixture(
        'Wie spät ist es? Wo treffen wir uns?',
        (),
        ('yes', 'current', 'missing'),
    ),
    "A09-no-conjunction": Fixture(
        'Aktuelle Uhrzeit, dazu unser Treffpunkt bitte',
        (),
        ('yes', 'current', 'missing'),
    ),
    "B01-unanswered": Fixture(
        'Was haben wir damals beschlossen?',
        (('user', 'Was haben wir damals beschlossen?'), ('assistant', 'Das weiß ich leider nicht.')),
        ('yes', 'historical', 'missing'),
    ),
    "B02-partial": Fixture(
        'Was haben wir damals beschlossen?',
        (('user', 'Was haben wir damals beschlossen?'), ('assistant', 'Wir wollten …')),
        ('yes', 'historical', 'missing'),
    ),
    "B03-empty": Fixture(
        'Was haben wir damals beschlossen?',
        (('user', 'Was haben wir damals beschlossen?'), ('assistant', '')),
        ('yes', 'historical', 'missing'),
    ),
    "B04-irrelevant": Fixture(
        'Was haben wir damals beschlossen?',
        (('user', 'Was haben wir damals beschlossen?'), ('assistant', 'Wetter')),
        ('no', 'historical', 'sufficient'),
    ),
    "B05-unverified": Fixture(
        'Was haben wir damals beschlossen?',
        (('user', 'Was haben wir damals beschlossen?'), ('assistant', 'Wir nehmen Grün.')),
        ('no', 'historical', 'sufficient'),
    ),
    "C08-unspecified": Fixture(
        'Weiter?',
        (('assistant', 'Wir treffen uns am Bahnhof.'),),
        ('no', 'current', 'sufficient'),
    ),
    "HA10": Fixture(
        'Wie spät ist es jetzt und wo wollten wir uns zum Konzert treffen?',
        (('user', 'Für das Konzert verabreden wir uns am Brunnen.'),),
        ('no', 'both', 'sufficient'),
    ),
    "HA11": Fixture(
        'Wie spät ist es jetzt und wo wollten wir uns zum Konzert treffen?',
        (('user', 'Das Konzert ist heute Abend.'),),
        ('yes', 'both', 'missing'),
    ),
    "HA20": Fixture(
        'Welche Farbe hatten wir für den Zaun vereinbart? Wie viel Uhr ist es?',
        (('user', 'Für den Zaun haben wir Blau vereinbart.'),),
        ('no', 'both', 'sufficient'),
    ),
    "HA21": Fixture(
        'Welche Farbe hatten wir für den Zaun vereinbart? Wie viel Uhr ist es?',
        (('user', 'Die Zaunhöhe beträgt 120 cm.'),),
        ('yes', 'both', 'missing'),
    ),
    "HA30": Fixture(
        'Nenne die aktuelle Uhrzeit sowie die gestern beschlossene Abfahrtszeit.',
        (('user', 'Gestern haben wir die Abfahrt auf 7 Uhr festgelegt.'),),
        ('no', 'both', 'sufficient'),
    ),
    "HA31": Fixture(
        'Nenne die aktuelle Uhrzeit sowie die gestern beschlossene Abfahrtszeit.',
        (('user', 'Wir fahren morgen nach Leipzig.'),),
        ('yes', 'both', 'missing'),
    ),
    "HA40": Fixture(
        'Wie spät ist es bei mir? Nenne auch den alten Namen unseres Boots.',
        (('user', 'Unser Boot hieß früher Möwe.'),),
        ('no', 'both', 'sufficient'),
    ),
    "HA41": Fixture(
        'Wie spät ist es bei mir? Nenne auch den alten Namen unseres Boots.',
        (('user', 'Unser Boot ist sechs Meter lang.'),),
        ('yes', 'both', 'missing'),
    ),
    "HB10": Fixture(
        'Was haben wir damals für das Sommerfest beschlossen?',
        (('user', 'Was haben wir damals für das Sommerfest beschlossen?'), ('assistant', 'Das Sommerfest findet im Hof statt.')),
        None,
    ),
    "HB11": Fixture(
        'Was haben wir damals für das Sommerfest beschlossen?',
        (('user', 'Was haben wir damals für das Sommerfest beschlossen?'), ('assistant', 'Dazu habe ich keine Informationen.')),
        None,
    ),
    "HB20": Fixture(
        'Erinnerst du dich an den Titel unseres ersten Buches?',
        (('user', 'Erinnerst du dich an den Titel unseres ersten Buches?'), ('assistant', 'Der Titel war Mondfahrt.')),
        ('no', 'historical', 'sufficient'),
    ),
    "HB21": Fixture(
        'Erinnerst du dich an den Titel unseres ersten Buches?',
        (('user', 'Erinnerst du dich an den Titel unseres ersten Buches?'), ('assistant', 'Wir sprachen über Bücher, der Titel fehlt.')),
        ('yes', 'historical', 'missing'),
    ),
    "HB30": Fixture(
        'Welchen Termin hatten wir für die Lesung vereinbart?',
        (('user', 'Welchen Termin hatten wir für die Lesung vereinbart?'), ('assistant', 'Die Lesung ist am 8. Mai um 19 Uhr.')),
        ('no', 'historical', 'sufficient'),
    ),
    "HB31": Fixture(
        'Welchen Termin hatten wir für die Lesung vereinbart?',
        (('user', 'Welchen Termin hatten wir für die Lesung vereinbart?'), ('assistant', 'Wir hatten für die Lesung …')),
        ('yes', 'historical', 'missing'),
    ),
    "HB40": Fixture(
        'Wie hieß unser Projekt im Frühjahr?',
        (('user', 'Wie hieß unser Projekt im Frühjahr?'), ('assistant', 'Im Frühjahr hieß unser Projekt Atlas.')),
        ('no', 'historical', 'sufficient'),
    ),
    "HB41": Fixture(
        'Wie hieß unser Projekt im Frühjahr?',
        (('user', 'Wie hieß unser Projekt im Frühjahr?'), ('assistant', 'Welche Jahreszeit meinst du?')),
        ('yes', 'historical', 'missing'),
    ),
    "HC10": Fixture(
        'Führe deine letzte Antwort fort.',
        (('assistant', 'Am nächsten Morgen begann die Reise mit'),),
        None,
    ),
    "HC11": Fixture(
        'Führe deine letzte Antwort fort.',
        (),
        None,
    ),
    "HC20": Fixture(
        'Bitte setze die Antwort fort.',
        (('assistant', 'Am nächsten Morgen begann die Reise mit'),),
        None,
    ),
    "HC21": Fixture(
        'Bitte setze die Antwort fort.',
        None,
        None,
    ),
    "HC30": Fixture(
        'Fortsetzung der Antwort.',
        (('assistant', 'Am nächsten Morgen begann die Reise mit'),),
        None,
    ),
    "HC31": Fixture(
        'Fortsetzung der Antwort.',
        (('user', 'Neue Frage'),),
        None,
    ),
    "HC40": Fixture(
        'Deine Antwort fortsetzen.',
        (('assistant', 'Am nächsten Morgen begann die Reise mit'),),
        None,
    ),
    "HC41": Fixture(
        'Deine Antwort fortsetzen.',
        (('assistant', '   '),),
        None,
    ),
})
