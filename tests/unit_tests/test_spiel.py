# Orca
#
# Copyright 2026 James Reilly
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public
# License along with this library; if not, write to the
# Free Software Foundation, Inc., Franklin Street, Fifth Floor,
# Boston MA  02110-1301 USA.

# pylint: disable=protected-access,import-outside-toplevel

"""Tests the Spiel backend against a recording stand-in for libspiel."""

from __future__ import annotations

import enum
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest


class VoiceFeature(enum.IntFlag):
    """The subset of Spiel.VoiceFeature the backend uses."""

    NONE = 0
    EVENTS_WORD = 1 << 0
    EVENTS_SENTENCE = 1 << 1
    EVENTS_RANGE = 1 << 2
    EVENTS_SSML_MARK = 1 << 3
    SSML_SAY_AS_CHARACTERS = 1 << 7
    SSML_SAY_AS_CHARACTERS_GLYPHS = 1 << 8
    SSML_PROSODY = 1 << 16


ESPEAK_FEATURES = (
    VoiceFeature.EVENTS_WORD
    | VoiceFeature.EVENTS_SENTENCE
    | VoiceFeature.SSML_SAY_AS_CHARACTERS
    | VoiceFeature.SSML_SAY_AS_CHARACTERS_GLYPHS
    | VoiceFeature.SSML_PROSODY
)


class Utterance:
    """Records the properties the backend gives an utterance."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.props = SimpleNamespace(**kwargs)


class Speaker:
    """Records utterances and lets tests emit libspiel's signals."""

    def __init__(self) -> None:
        self.spoken: list[Any] = []
        self.handlers: dict[int, tuple[str, Any]] = {}
        self._next_id = 1
        self.cancel = Mock()

    def connect(self, name: str, handler: Any, *args: Any) -> int:
        handler_id = self._next_id
        self._next_id += 1
        self.handlers[handler_id] = (name, lambda *values: handler(*values, *args))
        return handler_id

    def disconnect(self, handler_id: int) -> None:
        del self.handlers[handler_id]

    def speak(self, utterance: Any) -> None:
        self.spoken.append(utterance)

    def emit(self, name: str, *args: Any) -> None:
        for signal, handler in list(self.handlers.values()):
            if signal == name:
                handler(self, *args)


def make_voice(
    name: str = "Adam",
    languages: tuple[str, ...] = ("en", "en-gb", "en-us", "fr"),
    features: int = ESPEAK_FEATURES,
) -> Any:
    """Returns a stand-in for a Spiel.Voice."""

    return SimpleNamespace(
        props=SimpleNamespace(
            name=name,
            identifier=name.lower(),
            languages=list(languages),
            features=features,
        ),
    )


@pytest.fixture
def spiel_module(test_context, monkeypatch):
    """Returns orca.spiel, using the stand-ins for libspiel even if it is installed."""

    i18n = Mock()
    i18n._ = lambda value: value
    i18n.C_ = lambda _context, value: value
    i18n.ngettext = lambda singular, plural, count: singular if count == 1 else plural
    test_context.patch_module("orca.orca_i18n", i18n)
    test_context.patch_module("orca.orca_platform", Mock(version="test", revision=""))
    from orca import spiel

    monkeypatch.setattr(spiel.sound, "get_player", Mock())
    fake_spiel = SimpleNamespace(VoiceFeature=VoiceFeature, Utterance=Utterance)
    monkeypatch.setattr(spiel, "Spiel", fake_spiel, raising=False)
    monkeypatch.setattr(spiel, "_SPIEL_AVAILABLE", True)
    return spiel


@pytest.fixture
def spiel_server(spiel_module, monkeypatch):
    """Returns a Spiel server whose speaker records what it is asked to speak."""

    from orca import speechserver

    spiel = spiel_module

    server = spiel.SpeechServer.__new__(spiel.SpeechServer)
    speechserver.SpeechServer.__init__(server, "org.example.Speech.Provider")
    server._speaker = Speaker()
    server._provider = SimpleNamespace(
        props=SimpleNamespace(
            name="Example",
            well_known_name="org.example.Speech.Provider",
            voices=[make_voice(), make_voice("Bob", ("de", "de-ch"))],
        ),
    )
    server._current_voice = None
    server._current_language = ""
    server._voice_index = None
    server._current_capitalization_style = "none"
    server._current_voice_profiles = ()
    server._voices_id = None
    server._default_voice_name = "Example default voice"
    monkeypatch.setattr(server, "_debug_spiel_values", lambda *_args: None)
    return server


def spoken(server) -> list[Any]:
    """Returns the utterances given to the speaker, oldest first."""

    return server._speaker.spoken


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lang", "dialect", "expected"),
    [
        ("en", "us", "en-us"),
        ("en", "GB", "en-gb"),
        ("en", "", "en"),
        ("en", "au", "en"),
        ("fr", "ca", "fr"),
        ("de", "", "de"),
        ("it", "", ""),
    ],
)
def test_utterance_language_matches_family(spiel_server, lang, dialect, expected):
    """The provider is told the language to speak, like Speech Dispatcher's set_language()."""

    from orca.acss import ACSS
    from orca.speechserver import VoiceFamily

    family = VoiceFamily(
        {VoiceFamily.NAME: "Adam", VoiceFamily.LANG: lang, VoiceFamily.DIALECT: dialect}
    )
    spiel_server.speak("Hello world", ACSS({ACSS.FAMILY: family}))
    assert spoken(spiel_server)[-1].props.language == expected


@pytest.mark.unit
def test_utterance_language_uses_dialect_only_voice(spiel_server):
    """A voice with only dialects of the language still gets one of them."""

    from orca.acss import ACSS
    from orca.speechserver import VoiceFamily

    spiel_server._provider.props.voices = [make_voice("Carla", ("pt-br", "pt-pt"))]
    family = VoiceFamily(
        {VoiceFamily.NAME: "Carla", VoiceFamily.LANG: "pt", VoiceFamily.DIALECT: ""}
    )
    spiel_server.speak("Olá mundo", ACSS({ACSS.FAMILY: family}))
    assert spoken(spiel_server)[-1].props.language == "pt-br"


def say_all(server, chunks: list[tuple[str, int]]) -> list[tuple[int, int, int | None]]:
    """Starts Say All over chunks of (text, start offset); returns the progress reports."""

    from orca.acss import ACSS
    from orca.speechserver import SayAllContext

    contexts = [SayAllContext(None, text, start, start + len(text)) for text, start in chunks]
    reports: list[tuple[int, int, int | None]] = []

    def callback(context: SayAllContext, progress_type: int) -> None:
        reports.append((progress_type, context.current_offset, context.current_end_offset))

    server.say_all(iter((context, ACSS({})) for context in contexts), callback)
    return reports


@pytest.mark.unit
def test_say_all_word_events_report_document_offsets(spiel_server):
    """Word events become offsets relative to where the utterance starts, like index marks."""

    from orca.speechserver import SayAllContext

    reports = say_all(spiel_server, [("Hello wide world", 100), ("Next one", 117)])
    speaker = spiel_server._speaker
    utterance = spoken(spiel_server)[0]
    assert utterance.props.text == "Hello wide world"
    speaker.emit("utterance-started", utterance)
    speaker.emit("word-started", utterance, 6, 10)
    speaker.emit("utterance-finished", utterance)
    assert reports == [
        (SayAllContext.PROGRESS, 100, None),
        (SayAllContext.PROGRESS, 106, 110),
        (SayAllContext.COMPLETED, 116, None),
    ]

    # The next chunk is spoken, and the first chunk's handlers are gone.
    assert spoken(spiel_server)[1].props.text == "Next one"
    speaker.emit("word-started", utterance, 0, 5)
    assert len(reports) == 3
    speaker.emit("word-started", spoken(spiel_server)[1], 5, 8)
    assert reports[-1] == (SayAllContext.PROGRESS, 122, 125)


@pytest.mark.unit
def test_say_all_marks_report_document_offsets(spiel_server):
    """Voices with SSML marks get our numbered words back, as Speech Dispatcher does."""

    from orca.speechserver import SayAllContext

    spiel_server._provider.props.voices = [
        make_voice(features=VoiceFeature.EVENTS_SSML_MARK | VoiceFeature.EVENTS_WORD),
    ]
    reports = say_all(spiel_server, [("a < b", 10)])
    utterance = spoken(spiel_server)[0]
    assert utterance.props.is_ssml
    assert utterance.props.text == (
        '<speak><mark name="0:1"/>a <mark name="2:3"/>&lt; <mark name="4:5"/>b</speak>'
    )
    spiel_server._speaker.emit("mark-reached", utterance, "4:5")
    assert reports == [(SayAllContext.PROGRESS, 14, 15)]


@pytest.mark.unit
def test_say_all_cancel_reports_interruption(spiel_server):
    """Canceling stops Say All at the last reported word and disconnects from the speaker."""

    from orca.speechserver import SayAllContext

    reports = say_all(spiel_server, [("one two three", 0), ("four", 14)])
    utterance = spoken(spiel_server)[0]
    spiel_server._speaker.emit("word-started", utterance, 4, 7)
    spiel_server._speaker.emit("utterance-canceled", utterance)
    assert reports[-1] == (SayAllContext.INTERRUPTED, 4, 7)
    assert not spiel_server._speaker.handlers
    assert len(spoken(spiel_server)) == 1


@pytest.mark.unit
def test_ssml_offsets_map_back_to_text(spiel_module):
    """Ranges in SSML, including escaped characters, map back to the plain text."""

    spiel = spiel_module
    builder = spiel._SSMLBuilder("a < b", VoiceFeature.SSML_PROSODY, 100)
    ssml, is_ssml, offsets = builder.build()
    assert is_ssml
    assert ssml == '<speak><prosody range="+100%">a &lt; b</prosody></speak>'
    a, lt, b = ssml.index("a &lt;"), ssml.index("&lt;"), ssml.index("b</")
    to_source = spiel._SSMLBuilder.to_source_range
    assert to_source(offsets, a, a + 1) == (0, 1)
    assert to_source(offsets, lt, lt + 4) == (2, 3)
    assert to_source(offsets, b, b + 1) == (4, 5)
    assert to_source(offsets, b, len(ssml) + 10) == (4, 5)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("pitch_range", "expected"),
    [
        (5.0, "Hello world"),
        (10.0, '<speak><prosody range="+100%">Hello world</prosody></speak>'),
        (0.0, '<speak><prosody range="-100%">Hello world</prosody></speak>'),
        (7.5, '<speak><prosody range="+50%">Hello world</prosody></speak>'),
    ],
)
def test_pitch_range_uses_prosody(spiel_server, pitch_range, expected):
    """Pitch range maps to the same -100..100 scale as Speech Dispatcher's set_pitch_range()."""

    from orca.acss import ACSS

    spiel_server.speak("Hello world", ACSS({ACSS.PITCH_RANGE: pitch_range}))
    utterance = spoken(spiel_server)[-1]
    assert utterance.props.text == expected
    assert utterance.props.is_ssml == (pitch_range != 5.0)


@pytest.mark.unit
def test_pitch_range_needs_prosody_support(spiel_server):
    """Voices which cannot do SSML prosody are given the plain text."""

    from orca.acss import ACSS

    spiel_server._provider.props.voices = [make_voice(features=VoiceFeature.EVENTS_WORD)]
    spiel_server.speak("Hello world", ACSS({ACSS.PITCH_RANGE: 9.0}))
    assert spoken(spiel_server)[-1].props.text == "Hello world"


@pytest.mark.unit
def test_pitch_range_keeps_say_all_offsets(spiel_server):
    """Word offsets in the prosody-wrapped text still map back to the plain text."""

    from orca.acss import ACSS
    from orca.speechserver import SayAllContext

    spiel_server.set_default_voice({ACSS.PITCH_RANGE: 10.0})
    reports = say_all(spiel_server, [("Hello world", 20)])
    utterance = spoken(spiel_server)[0]
    start = utterance.props.text.index("world")
    spiel_server._speaker.emit("word-started", utterance, start, start + 5)
    assert reports == [(SayAllContext.PROGRESS, 26, 31)]


def name(symbol: str) -> str:
    """Returns the markup asking the voice to speak the name of symbol."""

    return f' <say-as interpret-as="characters">{symbol}</say-as> '


def text_for_level(server, text: str, level: str, acss: dict[str, Any] | None = None) -> str:
    """Returns what the voice is given for text at the punctuation level."""

    from orca.acss import ACSS
    from orca.speechserver import PunctuationStyle

    server.update_punctuation_level(PunctuationStyle[level.upper()])
    server.speak(text, ACSS(acss or {}))
    result = spoken(server)[-1].props.text
    return result.removeprefix("<speak>").removesuffix("</speak>")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("level", "expected"),
    [
        # Speech Dispatcher: "user example com (or not)."
        ("none", "user example com (or not)."),
        # Speech Dispatcher: "user at example dot com (or not)."
        ("some", f"user{name('@')}example{name('.')}com (or not)."),
        # Speech Dispatcher: "user at example dot com  left paren(or not right paren)."
        ("most", f"user{name('@')}example{name('.')}com {name('(')}(or not{name(')')})."),
        # Speech Dispatcher: "... left paren(or not right paren) dot."
        ("all", f"user{name('@')}example{name('.')}com {name('(')}(or not{name(')')}){name('.')}"),
    ],
)
def test_punctuation_levels_match_speech_dispatcher(spiel_server, level, expected):
    """Symbols are named at their level or above, and removed below it unless kept."""

    assert text_for_level(spiel_server, "user@example.com (or not).", level) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("none", "Pay: $5.99   9  off; see  3"),
        ("some", f"Pay: $5.99 {name('&amp;')} 9{name('%')} off; see {name('#')}3"),
        (
            "most",
            f"Pay{name(':')}: $5.99 {name('&amp;')} 9{name('%')} off{name(';')}; see {name('#')}3",
        ),
        (
            "all",
            (
                f"Pay{name(':')}: {name('$')}5.99 {name('&amp;')} 9{name('%')} off{name(';')}; "
                f"see {name('#')}3"
            ),
        ),
    ],
)
def test_punctuation_levels_with_numbers(spiel_server, level, expected):
    """Decimal points are left alone; other symbols follow their levels."""

    assert text_for_level(spiel_server, "Pay: $5.99 & 9% off; see #3", level) == expected


@pytest.mark.unit
def test_punctuation_in_words_and_numbers(spiel_server):
    """In-word apostrophes are named only at All; negative numbers are left to the voice."""

    assert text_for_level(spiel_server, "Don't go -5", "most") == "Don't go -5"
    assert text_for_level(spiel_server, "Don't go -5", "all") == f"Don{name(chr(39))}t go -5"
    assert text_for_level(spiel_server, "Wait... ok", "all") == f"Wait{name('…')}... ok"
    assert text_for_level(spiel_server, "Wait... ok", "most") == "Wait... ok"


@pytest.mark.unit
def test_punctuation_override_is_scoped_to_utterance(spiel_server):
    """Code presentation speaks all punctuation for its own utterance only."""

    from orca.speechserver import PunctuationStyle

    code = text_for_level(spiel_server, "x = 1", "none", {"punctuations": "all"})
    assert code == f"x {name('=')} 1"
    assert spiel_server._current_punctuation_level == PunctuationStyle.NONE
    spiel_server.speak("x = 1")
    assert spoken(spiel_server)[-1].props.text == "x   1"


@pytest.mark.unit
def test_punctuation_without_say_as_support(spiel_server):
    """Without say-as, symbols are still removed below their level, but otherwise left alone."""

    spiel_server._provider.props.voices = [make_voice(features=VoiceFeature.EVENTS_WORD)]
    assert text_for_level(spiel_server, "a@b.c", "none") == "a b c"
    assert text_for_level(spiel_server, "a@b.c", "all") == "a@b.c"
    assert not spoken(spiel_server)[-1].props.is_ssml


@pytest.mark.unit
def test_punctuation_keeps_say_all_offsets(spiel_server):
    """Word offsets after a symbol's name still map back to the plain text."""

    from orca.speechserver import PunctuationStyle, SayAllContext

    spiel_server.update_punctuation_level(PunctuationStyle.SOME)
    reports = say_all(spiel_server, [("me@home now", 50)])
    utterance = spoken(spiel_server)[0]
    start = utterance.props.text.index("now")
    spiel_server._speaker.emit("word-started", utterance, start, start + 3)
    assert reports == [(SayAllContext.PROGRESS, 58, 61)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cap_style", "expected", "icon"),
    [
        # Speech Dispatcher lowercases the character so the synthesizer adds nothing.
        ("none", "<speak>" + name("a").strip() + "</speak>", False),
        # Speech Dispatcher has the synthesizer say "capital" for this character only.
        ("spell", "<speak>capital " + name("A").strip() + "</speak>", False),
        # Speech Dispatcher's icon is a sound before the letter.
        ("icon", "<speak>" + name("A").strip() + "</speak>", True),
        (None, "<speak>" + name("A").strip() + "</speak>", False),
    ],
)
def test_capitalization_style_for_characters(spiel_server, cap_style, expected, icon):
    """Each capitalization style presents a capital letter as Speech Dispatcher does."""

    from orca import sound
    from orca.acss import ACSS
    from orca.speechserver import CapitalizationStyle

    spiel_server._provider.props.voices = [make_voice(features=VoiceFeature.SSML_SAY_AS_CHARACTERS)]
    style = CapitalizationStyle(cap_style) if cap_style else None
    spiel_server.speak_character("A", ACSS({}), style)
    assert spoken(spiel_server)[-1].props.text == expected
    assert sound.get_player.return_value.play.called == icon


@pytest.mark.unit
def test_capitalization_spell_without_say_as(spiel_server):
    """Voices without say-as support are given the plain words."""

    from orca.acss import ACSS
    from orca.speechserver import CapitalizationStyle

    spiel_server._provider.props.voices = [make_voice(features=VoiceFeature.EVENTS_WORD)]
    spiel_server.speak_character("B", ACSS({}), CapitalizationStyle.SPELL)
    assert spoken(spiel_server)[-1].props.text == "capital B"


@pytest.mark.unit
@pytest.mark.parametrize("method", ["speak", "speak_key_event"])
@pytest.mark.parametrize(("style", "icon"), [("icon", True), ("spell", False), ("none", False)])
def test_capitalization_icon_applies_to_every_capital(spiel_server, method, style, icon):
    """Like Speech Dispatcher's global setting, only the icon style applies outside characters."""

    from orca import sound

    spiel_server.update_capitalization_style(style)
    argument: Any = "Q"
    if method == "speak_key_event":
        argument = Mock()
        argument.get_key_name.return_value = "Q"
        argument.get_locking_state_string.return_value = ""
    getattr(spiel_server, method)(argument)
    assert sound.get_player.return_value.play.called == icon
    assert "capital" not in spoken(spiel_server)[-1].props.text


@pytest.mark.unit
@pytest.mark.parametrize("character", ["<", "&", ">"])
def test_characters_are_escaped(spiel_server, character):
    """Characters spoken by name are escaped so the SSML stays well formed."""

    from orca.acss import ACSS

    spiel_server.speak_character(character, ACSS({}))
    text = spoken(spiel_server)[-1].props.text
    escaped = {"<": "&lt;", "&": "&amp;", ">": "&gt;"}[character]
    assert f">{escaped}</say-as>" in text


class ListModel(list):
    """A list which, like a Gio.ListModel, can be connected to."""

    def connect(self, *_args: Any) -> int:
        return 1

    def disconnect(self, _handler_id: int) -> None:
        return


def make_provider(well_known_name: str, name: str, voices: list[Any] | None = None) -> Any:
    """Returns a stand-in for a Spiel.Provider."""

    return SimpleNamespace(
        props=SimpleNamespace(
            name=name,
            well_known_name=well_known_name,
            voices=ListModel(voices if voices is not None else [make_voice()]),
        ),
    )


@pytest.mark.unit
def test_output_module_ids_round_trip(spiel_server, monkeypatch):
    """The current synthesizer is reported with the id the synthesizer list and setter use."""

    from orca import spiel

    espeak = make_provider("org.espeak.Speech.Provider", "eSpeak NG")
    piper = make_provider("ai.piper.Speech.Provider", "Piper")
    providers = {p.props.well_known_name: p for p in (espeak, piper)}
    monkeypatch.setattr(spiel.SpeechServer, "_active_providers", providers)
    monkeypatch.setattr(spiel.SpeechServer, "_active_servers", {})
    spiel_server._provider = espeak
    spiel_server._id = espeak.props.well_known_name
    monkeypatch.setattr(spiel_server, "update_voices", lambda *_args: None)

    assert spiel_server.list_output_modules() == (
        "org.espeak.Speech.Provider",
        "ai.piper.Speech.Provider",
    )
    assert spiel_server.get_output_module() == "org.espeak.Speech.Provider"
    spiel_server.set_output_module("ai.piper.Speech.Provider")
    assert spiel_server.get_output_module() == "ai.piper.Speech.Provider"
    spiel_server.set_output_module("not.a.Provider")
    assert spiel_server.get_output_module() == "ai.piper.Speech.Provider"


@pytest.mark.unit
def test_is_responsive_pings_the_provider(spiel_server, monkeypatch):
    """The health check is a D-Bus round trip to the provider, bounded by the timeout."""

    from orca import spiel

    bus = Mock()
    monkeypatch.setattr(spiel.Gio, "bus_get_sync", Mock(return_value=bus))
    assert spiel_server.is_responsive(timeout=1.5)
    args = bus.call_sync.call_args.args
    assert args[0] == "org.example.Speech.Provider"
    assert args[2:4] == ("org.freedesktop.DBus.Peer", "Ping")
    assert args[7] == 1500

    bus.call_sync.side_effect = spiel.GLib.Error("Timeout was reached")
    assert not spiel_server.is_responsive()


@pytest.mark.unit
def test_is_responsive_without_provider(spiel_server):
    """Without a provider there is nothing to speak with."""

    spiel_server._provider = None
    assert not spiel_server.is_responsive()


@pytest.fixture
def piper_like_server(spiel_server):
    """A server whose provider, like Piper, has one language per voice."""

    spiel_server._provider.props.voices = [
        make_voice("amy", ("en-us",)),
        make_voice("alan", ("en-gb",)),
        make_voice("thorsten", ("de-de",)),
        make_voice("siwis", ("fr-fr",)),
    ]
    return spiel_server


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "lang", "dialect", "expected"),
    [
        ("alan", "en", "gb", "alan"),
        # The language comes first, as with Speech Dispatcher.
        ("alan", "de", "", "thorsten"),
        ("Example default voice", "fr", "", "siwis"),
        ("", "en", "gb", "alan"),
        ("", "en", "au", "amy"),
        # No voice speaks the language; use the named one.
        ("thorsten", "it", "", "thorsten"),
        ("", "it", "", "amy"),
    ],
)
def test_voice_selection(piper_like_server, name, lang, dialect, expected):
    """The voice for a family is chosen by language, then name."""

    from orca.speechserver import VoiceFamily

    family = VoiceFamily(
        {VoiceFamily.NAME: name, VoiceFamily.LANG: lang, VoiceFamily.DIALECT: dialect},
    )
    assert piper_like_server._get_voice(family).props.name == expected


@pytest.mark.unit
def test_voice_family_applies_per_utterance(piper_like_server):
    """Setting the voice does not stop voice types and language switching from applying."""

    from orca.acss import ACSS
    from orca.speechserver import VoiceFamily

    server = piper_like_server
    server.set_voice_family(VoiceFamily({VoiceFamily.NAME: "alan", VoiceFamily.LANG: "en"}))
    german = VoiceFamily({VoiceFamily.NAME: "", VoiceFamily.LANG: "de", VoiceFamily.DIALECT: ""})
    server.speak("Guten Tag", ACSS({ACSS.FAMILY: german}))
    assert spoken(server)[-1].props.voice.props.name == "thorsten"
    family = server.get_voice_family()
    assert (family[VoiceFamily.NAME], family[VoiceFamily.LANG]) == ("thorsten", "de")
    assert family[VoiceFamily.DIALECT] == "de"


@pytest.mark.unit
def test_voice_index_follows_voice_changes(piper_like_server):
    """A change in the provider's voices is picked up."""

    from orca.speechserver import VoiceFamily

    server = piper_like_server
    italian = VoiceFamily({VoiceFamily.NAME: "", VoiceFamily.LANG: "it", VoiceFamily.DIALECT: ""})
    assert server._get_voice(italian).props.name == "amy"
    server._provider.props.voices = [*server._provider.props.voices, make_voice("paola", ("it",))]
    server.update_voices(server._provider.props.voices)
    assert server._get_voice(italian).props.name == "paola"
    assert ("paola", "it", None) in server._current_voice_profiles
