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
def spiel_server(test_context, monkeypatch):
    """Returns a Spiel server whose speaker records what it is asked to speak."""

    i18n = Mock()
    i18n._ = lambda value: value
    i18n.C_ = lambda _context, value: value
    i18n.ngettext = lambda singular, plural, count: singular if count == 1 else plural
    test_context.patch_module("orca.orca_i18n", i18n)
    from orca import speechserver, spiel

    fake_spiel = SimpleNamespace(VoiceFeature=VoiceFeature, Utterance=Utterance)
    monkeypatch.setattr(spiel, "Spiel", fake_spiel, raising=False)
    monkeypatch.setattr(spiel, "_SPIEL_AVAILABLE", True)

    server = spiel.SpeechServer.__new__(spiel.SpeechServer)
    speechserver.SpeechServer.__init__(server, "org.example.Speech.Provider")
    server._speaker = Mock()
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

    return [call.args[0] for call in server._speaker.speak.call_args_list]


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
