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
    from orca import spiel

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
@pytest.mark.parametrize(
    ("ssml_range", "expected"),
    [((7, 8), (0, 1)), ((9, 13), (2, 3)), ((14, 15), (4, 5)), ((14, 30), (4, 5))],
)
def test_ssml_offsets_map_back_to_text(spiel_module, ssml_range, expected):
    """Ranges in SSML, including escaped characters, map back to the plain text."""

    spiel = spiel_module
    builder = spiel._SSMLBuilder("a < b", 0)
    ssml, offsets = builder.build()
    assert ssml == "<speak>a &lt; b</speak>"
    assert spiel._SSMLBuilder.to_source_range(offsets, *ssml_range) == expected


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
