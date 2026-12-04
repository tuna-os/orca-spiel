# Copyright 2006, 2007, 2008, 2009 Brailcom, o.p.s.
# Copyright © 2024 GNOME Foundation Inc.
#
# Author: Andy Holmes <andyholmes@gnome.org>
# Contributor: Tomas Cerha <cerha@brailcom.org>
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

# pylint: disable=broad-exception-caught
# pylint: disable=too-many-instance-attributes
# pylint: disable=too-many-statements
# pylint: disable=too-many-locals

"""Provides an Orca speech server for Spiel backend."""

from __future__ import annotations

import time
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar
from xml.sax.saxutils import escape as xml_escape

import gi
from gi.repository import Gio, GLib

try:
    gi.require_version("Spiel", "1.0")
    from gi.repository import Spiel  # pylint: disable=no-name-in-module

    _SPIEL_AVAILABLE = True
except Exception:
    _SPIEL_AVAILABLE = False

from . import debug, guilabels, messages, sound, speechserver, systemd
from .acss import ACSS
from .speechserver import CapitalizationStyle, PunctuationStyle, VoiceFamily
from .ssml import SSML

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from . import input_event


class _Preserve(Enum):
    """When a symbol is kept in the text, for its effect on prosody."""

    NEVER = 0
    ALWAYS = 1
    UNLESS_SPOKEN = 2


def _symbol_table() -> dict[str, tuple[PunctuationStyle, _Preserve]]:
    """Returns the level at which each symbol is spoken, and when the symbol is kept.

    These match Speech Dispatcher's symbol pre-processing (symbols.dic, from NVDA) for the
    ASCII and common typographic symbols. Speech Dispatcher replaces a symbol with its name
    at the symbol's level or above; below it, the symbol is removed unless it is preserved
    for prosody. The names come from the synthesizer, so they are not part of this table.
    """

    groups = (
        (PunctuationStyle.ALL, _Preserve.NEVER, "!?'§！？؟"),
        (PunctuationStyle.ALL, _Preserve.UNLESS_SPOKEN, "$£€¢¥ƒ¤"),
        (PunctuationStyle.ALL, _Preserve.ALWAYS, ",、،…"),
        (PunctuationStyle.MOST, _Preserve.NEVER, '";[]\\^_`{}|¦~·‚„“”‘’\u00ad●○¨¯´¸¶؛；'),
        (PunctuationStyle.MOST, _Preserve.UNLESS_SPOKEN, ":："),
        (PunctuationStyle.MOST, _Preserve.ALWAYS, "()-–—«»"),
        (
            PunctuationStyle.SOME,
            _Preserve.NEVER,
            "#%‰&*./@．¡¿′″‴•■▪◾□◦⇨➔➢❖♣♦◆°µ®™©←↑→↓✓✔†‡+−×⋅∕⁄÷∓±=<>",
        ),
        (PunctuationStyle.SOME, _Preserve.UNLESS_SPOKEN, "₹"),
    )
    return {symbol: (level, preserve) for level, preserve, symbols in groups for symbol in symbols}


class _SSMLBuilder:
    """Converts plain text to what a voice should be given, remembering where it came from.

    Providers report word, sentence, and range events as character offsets into the text
    they were given, markup included. The source offsets let us map those back to offsets
    in the plain text, as Speech Dispatcher's index marks do.
    """

    _ESCAPES: ClassVar[dict[str, str]] = {"<": "&lt;", ">": "&gt;", "&": "&amp;"}
    _SYMBOLS: ClassVar[dict[str, tuple[PunctuationStyle, _Preserve]]] = _symbol_table()
    _SENTENCE_FOLLOWERS: ClassVar[str] = "\"'”’)"

    def __init__(
        self,
        text: str,
        features: int,
        pitch_range: int = 0,
        punctuation: PunctuationStyle | None = None,
    ) -> None:
        self._text = text
        self._features = features
        self._pitch_range = pitch_range
        self._punctuation = punctuation
        # (string, source offset, whether the string is markup)
        self._pieces: list[tuple[str, int, bool]] = []

    def _supports(self, feature: Any) -> bool:
        return bool(self._features & feature)

    def _has_pitch_range(self) -> bool:
        return self._pitch_range != 0 and self._supports(Spiel.VoiceFeature.SSML_PROSODY)

    def _symbol_at(self, i: int) -> tuple[str, int, PunctuationStyle, _Preserve] | None:
        """Returns the symbol at i, its length in the text, level, and preservation."""

        text = self._text
        character = text[i]
        before = text[i - 1] if i > 0 else ""
        after = text[i + 1] if i + 1 < len(text) else ""

        # Speech Dispatcher's "complex symbols", which depend on the context.
        if text.startswith("...", i) and before != ".":
            length = 3
            while text.startswith(".", i + length):
                length += 1
            return "…", length, PunctuationStyle.ALL, _Preserve.ALWAYS
        if (
            character == "."
            and after.isdigit()
            and (not before or before in " -" or before.isdigit())
        ):
            # A decimal point.
            return None
        if (
            character in "-−"
            and after
            and (after.isdigit() or after in "$£€¥.")
            and not (before.isalnum() or before == "_")
        ):
            # A negative number. Like Speech Dispatcher, leave it to the synthesizer.
            return None
        if character in ".!?" and before and not before.isspace() and before != character:
            if not after or after.isspace() or after in self._SENTENCE_FOLLOWERS:
                return character, 1, PunctuationStyle.ALL, _Preserve.ALWAYS
        if character in ";:" and before and not before.isspace() and before != character:
            if not after or after.isspace():
                return character, 1, PunctuationStyle.MOST, _Preserve.ALWAYS
        if character in "'’" and before.isalnum():
            return character, 1, PunctuationStyle.ALL, _Preserve.UNLESS_SPOKEN

        if character not in self._SYMBOLS:
            return None
        level, preserve = self._SYMBOLS[character]
        return character, 1, level, preserve

    def _add_symbol(self, i: int) -> int:
        """Adds the symbol at i, if any, and returns how many characters it took."""

        assert self._punctuation is not None
        symbol = self._symbol_at(i)
        if symbol is None:
            return 0

        name, length, level, preserve = symbol
        original = self._text[i : i + length]
        spoken = self._punctuation.value <= level.value
        if not spoken:
            # Speech Dispatcher removes symbols it does not speak, unless they are preserved.
            kept = preserve in (_Preserve.ALWAYS, _Preserve.UNLESS_SPOKEN)
            self._pieces.append((original if kept else " " * length, i, False))
            return length

        if not self._supports(Spiel.VoiceFeature.SSML_SAY_AS_CHARACTERS):
            # We cannot ask the voice for the symbol's name. Leave the symbol to the voice.
            self._pieces.append((original, i, False))
            return length

        # The synthesizer provides the name of the symbol, in the language being spoken.
        escaped = self._ESCAPES.get(name, name)
        self._pieces.append((f' <say-as interpret-as="characters">{escaped}</say-as> ', i, True))
        # eSpeak speaks a full stop after the name of a full stop as "dot".
        if preserve == _Preserve.ALWAYS and name != ".":
            self._pieces.append((original, i, False))
        return length

    def build(self) -> tuple[str, bool, list[int] | None]:
        """Returns the text for the voice, whether it is SSML, and the source offsets.

        The source offsets are None if the text for the voice has the same offsets as the
        plain text. Otherwise, they have the source offset of each character, plus one
        extra item, the length of the text, so that the exclusive end offset of a range
        ending with the SSML also maps to a source offset.
        """

        text = self._text
        word_ends = {}
        if self._supports(Spiel.VoiceFeature.EVENTS_SSML_MARK):
            word_ends = dict(SSML.get_word_offsets(text))

        i = 0
        while i < len(text):
            if i in word_ends:
                self._pieces.append((f'<mark name="{i}:{word_ends[i]}"/>', i, True))
            if self._punctuation is not None and (length := self._add_symbol(i)):
                i += length
                continue
            self._pieces.append((text[i], i, False))
            i += 1

        if not self._has_pitch_range() and not any(markup for _, _, markup in self._pieces):
            # Removed symbols are replaced by spaces, so the offsets are unchanged.
            return "".join(string for string, _, _ in self._pieces), False, None

        parts: list[str] = []
        sources: list[int] = []

        def append(string: str, source: int) -> None:
            parts.append(string)
            sources.extend([source] * len(string))

        append("<speak>", 0)
        if self._has_pitch_range():
            # A relative change in percent, as in SSML 1.1. For eSpeak, whose default range
            # is 50, this gives the same range Speech Dispatcher's eSpeak module sets.
            append(f'<prosody range="{self._pitch_range:+d}%">', 0)
        for string, source, markup in self._pieces:
            if markup:
                append(string, source)
                continue
            for k, character in enumerate(string):
                append(self._ESCAPES.get(character, character), source + k)
        if self._has_pitch_range():
            append("</prosody>", len(text))
        append("</speak>", len(text))
        sources.append(len(text))
        return "".join(parts), True, sources

    @staticmethod
    def to_source_range(
        offsets: list[int] | None,
        start: int,
        end: int,
    ) -> tuple[int, int]:
        """Maps a [start, end) range in the built SSML to a range in the source text."""

        if offsets is None:
            return start, end

        last = len(offsets) - 1
        start = max(0, min(start, last))
        end = max(start, min(end, last))
        source_start = offsets[start]
        source_end = offsets[end - 1] + 1 if end > start else source_start
        return source_start, max(source_start, min(source_end, offsets[last]))


class _VoiceIndex:
    """The voices of a provider, by name and by language."""

    def __init__(self, voices: Any) -> None:
        self.voices = voices
        self.by_name: dict[str, list[Any]] = {}
        self._by_language: dict[str, list[Any]] = {}
        for voice in voices:
            self.by_name.setdefault(voice.props.name, []).append(voice)
            seen: set[str] = set()
            for language in voice.props.languages:
                tag = language.lower().replace("_", "-")
                # A voice for a dialect is also a voice for the language.
                for key in (tag, "*" + tag.partition("-")[0]):
                    if key not in seen:
                        seen.add(key)
                        self._by_language.setdefault(key, []).append(voice)

    def for_language(self, language: str, dialect: str) -> list[Any]:
        """Returns the voices for language-dialect, or else for language, in provider order."""

        if not language:
            return []
        if dialect and (voices := self._by_language.get(f"{language}-{dialect}")):
            return voices
        return self._by_language.get(language) or self._by_language.get("*" + language, [])


class SpeechServer(speechserver.SpeechServer):
    """Spiel speech server for Orca."""

    _active_providers: ClassVar[dict[str, Any]] = {}
    _LOG_PREFIX: ClassVar[str] = "SPIEL"

    DEFAULT_SPEAKER: Any = None

    _voice_index: _VoiceIndex | None = None

    # A short click, like eSpeak's capitals sound which Speech Dispatcher's "icon" uses.
    _CAPITALIZATION_ICON_DURATION: ClassVar[float] = 0.03
    _CAPITALIZATION_ICON_FREQUENCY: ClassVar[int] = 1600
    _CAPITALIZATION_ICON_VOLUME: ClassVar[float] = 0.5

    @staticmethod
    def get_factory_name() -> str:
        return guilabels.SPIEL

    @staticmethod
    def get_speech_servers() -> list[speechserver.SpeechServer]:
        servers = []
        default = SpeechServer._get_speech_server(SpeechServer.DEFAULT_SERVER_ID)
        if default is not None:
            servers.append(default)
            for provider in SpeechServer.DEFAULT_SPEAKER.props.providers:
                server = SpeechServer._get_speech_server(provider.props.well_known_name)
                if server is not None:
                    servers.append(server)
        return servers

    @classmethod
    def _update_providers(cls, providers: Any, *_args: Any) -> None:
        """Shutdown unavailable providers."""

        cls._SERVER_NAMES = {SpeechServer.DEFAULT_SERVER_ID: guilabels.DEFAULT_SYNTHESIZER}
        for provider in providers:
            cls._SERVER_NAMES[provider.props.well_known_name] = provider.props.name

        # Shutdown unavailable providers
        for well_known_name, server in list(cls._active_servers.items()):
            if well_known_name not in cls._SERVER_NAMES:
                server.shutdown()

        cls._active_providers = {p.props.well_known_name: p for p in providers}

        # Update the default server's voices
        if len(providers) > 0 and cls.DEFAULT_SERVER_ID in cls._active_servers:
            server = cls._active_servers[cls.DEFAULT_SERVER_ID]
            assert isinstance(server, SpeechServer)
            server.update_voices(providers[0].props.voices)

    def update_voices(self, voices: Any, *_args: Any) -> None:
        """Update the list of known voices for the server.

        get_voice_families() prepends the list with the locale default and
        the default family.
        """
        tokens = ["SPIEL: Updating voices for provider", self._id, ", got", len(voices), "voices"]
        debug.print_tokens(debug.LEVEL_INFO, tokens, True)

        # Providers such as eSpeak offer each of their many voices in each of their many
        # languages, so this can be tens of thousands of profiles.
        voice_profiles = [
            (voice.props.name, language, None)
            for voice in voices
            for language in voice.props.languages
        ]
        self._current_voice_profiles = tuple(voice_profiles)
        self._voice_index = None
        tokens = ["SPIEL: Updated voice profiles:", len(voice_profiles), "profiles"]
        debug.print_tokens(debug.LEVEL_INFO, tokens, True)

    # *** Instance methods ***

    @classmethod
    def _ensure_speaker(cls) -> None:
        """Creates the speaker shared by all providers, if it does not exist yet."""

        if not _SPIEL_AVAILABLE or SpeechServer.DEFAULT_SPEAKER is not None:
            return

        SpeechServer.DEFAULT_SPEAKER = Spiel.Speaker.new_sync(None)
        SpeechServer.DEFAULT_SPEAKER.props.providers.connect(
            "items-changed",
            SpeechServer._update_providers,
        )
        SpeechServer._update_providers(SpeechServer.DEFAULT_SPEAKER.props.providers)

    def __init__(self, server_id: str) -> None:
        # The providers are only known once there is a speaker.
        try:
            SpeechServer._ensure_speaker()
        except Exception as error:
            tokens = ["ERROR: Spiel speaker could not be created:", error]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)

        # The speechServerInfo setting is not connected to the speechServerFactory. As a result,
        # the user's chosen server (synthesizer) might be from speech-dispatcher.
        if (
            server_id != SpeechServer.DEFAULT_SERVER_ID
            and server_id not in SpeechServer._active_providers
        ):
            server_id = SpeechServer.DEFAULT_SERVER_ID

        super().__init__(server_id)
        self._speaker: Any = None
        self._current_voice_profiles = ()
        self._provider: Any = None
        self._voices_id: int | None = None
        self._default_voice_name: str = ""
        self._current_voice: Any = None
        self._voice_index = None
        self._current_language: str = ""
        self._current_capitalization_style: str = CapitalizationStyle.NONE.value
        if not _SPIEL_AVAILABLE:
            msg = "ERROR: Spiel is not available"
            debug.print_message(debug.LEVEL_WARNING, msg, True)
            return

        try:
            self._init()
        except Exception as error:
            debug.print_exception(debug.LEVEL_WARNING)
            tokens = ["ERROR: Spiel service failed to connect", error]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
        else:
            SpeechServer._active_servers[server_id] = self

    def _get_rate(self, acss_rate: float) -> float:
        # The default 50 (0-100) to Spiel's 1.0 (0.1-10.0)
        if acss_rate == 100:
            return 10.0
        rate = (acss_rate / 100.0) * 2
        if acss_rate > 50:
            rate += (rate % 1) * 9
        return max(0.1, min(rate, 10.0))

    def _get_pitch(self, acss_pitch: float) -> float:
        # The default 5.0 (0-10.0) is mapped to Spiel's 1.0 (0-2.0)
        pitch = acss_pitch / 5.0
        return max(0.0, min(pitch, 2.0))

    def _get_punctuation_level(self, acss: ACSS) -> PunctuationStyle:
        """Returns the punctuation level for acss, which code presentation may override."""

        punctuation = acss.get(ACSS.PUNCTUATIONS)
        if punctuation:
            try:
                return PunctuationStyle[str(punctuation).upper()]
            except KeyError:
                pass
        return self._current_punctuation_level

    def _get_pitch_range(self, acss_pitch_range: float) -> int:
        # The default 5.0 (0-10.0) is mapped to no change (-100%-+100%), the same
        # mapping Speech Dispatcher uses for its pitch range (-100-100).
        return int(20 * max(0, min(10, acss_pitch_range)) - 100)

    def _get_volume(self, acss_volume: float) -> float:
        # The default 5.0 (0-10.0) to Spiel's 1.0 (0-2.0)
        volume = acss_volume / 10.0
        return max(0.0, min(volume, 2.0))

    def _get_language(self, acss_family: VoiceFamily | None) -> str:
        lang, dialect = self._get_language_and_dialect(acss_family)
        if not dialect:
            return lang
        return lang + "-" + dialect

    def _get_utterance_language(self, voice: Any, acss_family: VoiceFamily | None) -> str:
        """Returns the language voice should speak, preferring the one acss_family asks for.

        Providers such as eSpeak offer each voice in many languages and use the utterance's
        language to choose the pronunciation rules. Without it, they fall back to their own
        default language. Like Speech Dispatcher's set_language(), this prefers an exact
        language-dialect match, then the language alone, then any dialect of the language.
        """

        lang, dialect = self._normalized_language_and_dialect(
            *self._get_language_and_dialect(acss_family)
        )
        if not lang:
            return ""

        languages = list(voice.props.languages)
        if not languages:
            return self._get_language(acss_family)

        wanted = f"{lang}-{dialect}" if dialect else lang
        same_language = []
        for language in languages:
            normalized = language.lower().replace("_", "-")
            if normalized == wanted:
                return language
            if normalized == lang or normalized.startswith(f"{lang}-"):
                same_language.append(language)

        for language in same_language:
            if language.lower() == lang:
                return language
        return same_language[0] if same_language else ""

    def _get_voice_index(self, voices: Any) -> _VoiceIndex:
        """Returns the index of voices, building it if voices changed."""

        if self._voice_index is None or self._voice_index.voices is not voices:
            self._voice_index = _VoiceIndex(voices)
        return self._voice_index

    def _get_voice(self, acss_family: VoiceFamily | None) -> Any:
        """Return a Spiel voice for an ACSS family.

        Like Speech Dispatcher, which sets the language and then the synthesis voice, the
        language comes first: the named voice is used if it speaks the language-dialect, or
        else the language; otherwise the first voice which does. Failing that, the named
        voice, or any voice. This method may return None, in the rare case no voices are
        available.
        """
        # Use voices from the current provider, not all voices from the speaker
        if self._provider is None or len(self._provider.props.voices) == 0:
            tokens = ["SPIEL: No voices available for provider", self._id]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
            return None

        if acss_family is None:
            acss_family = VoiceFamily(None)
        acss_name = acss_family.get(speechserver.VoiceFamily.NAME)
        if acss_name == self._default_voice_name:
            acss_name = None
        lang, dialect = self._normalized_language_and_dialect(
            *self._get_language_and_dialect(acss_family)
        )

        index = self._get_voice_index(self._provider.props.voices)
        candidates = index.for_language(lang, dialect)
        named = index.by_name.get(acss_name, []) if acss_name else []
        for voice in named:
            if not candidates or voice in candidates:
                return voice
        if candidates:
            return candidates[0]
        if named:
            return named[0]
        return self._provider.props.voices[0]

    def _debug_spiel_values(self, prefix: str = "") -> None:
        if debug.debugLevel > debug.LEVEL_INFO:
            return

        try:
            rate_val = self._get_rate(self._current_voice_properties.get(ACSS.RATE, 50.0))
            pitch_val = self._get_pitch(self._current_voice_properties.get(ACSS.AVERAGE_PITCH, 5.0))
            pitch_range_val = self._get_pitch_range(
                self._current_voice_properties.get(ACSS.PITCH_RANGE, 5.0),
            )
            volume_val = self._get_volume(self._current_voice_properties.get(ACSS.GAIN, 5.0))
            language = self._get_language(
                self._current_voice_properties.get(ACSS.FAMILY, VoiceFamily(None)),
            )
            rate = str(rate_val)
            pitch = str(pitch_val)
            pitch_range = f"{pitch_range_val:+d}%"
            volume = str(volume_val)
        except Exception:
            rate = pitch = pitch_range = volume = language = "(exception occurred)"

        family = self._current_voice_properties.get(ACSS.FAMILY)

        punctuation_style = self._current_punctuation_level.name

        tokens = [
            "SPIEL:",
            prefix,
            "\nORCA rate",
            self._current_voice_properties.get(ACSS.RATE),
            ", pitch",
            self._current_voice_properties.get(ACSS.AVERAGE_PITCH),
            ", pitch-range",
            self._current_voice_properties.get(ACSS.PITCH_RANGE),
            ", volume",
            self._current_voice_properties.get(ACSS.GAIN),
            ", language",
            self._get_language_and_dialect(family)[0],
            ", punctuation:",
            punctuation_style,
            "\nSPIEL rate",
            rate,
            ", pitch",
            pitch,
            ", pitch-range",
            pitch_range,
            ", volume",
            volume,
            ", language",
            language,
        ]
        debug.print_tokens(debug.LEVEL_INFO, tokens, True)

    def _init(self) -> None:
        # Maintain a speaker singleton for all providers
        SpeechServer._ensure_speaker()

        self._speaker = SpeechServer.DEFAULT_SPEAKER
        self._current_voice_properties = {}
        self._default_voice_name = guilabels.SPEECH_DEFAULT_VOICE % SpeechServer._SERVER_NAMES.get(
            self._id,
            self._id,
        )

        if not SpeechServer._active_providers:
            msg = "ERROR: No Spiel providers available."
            debug.print_message(debug.LEVEL_WARNING, msg, True)
            systemd.get_manager().set_status("Speech", "not connected")
            return

        self._provider = SpeechServer._active_providers.get(self._id)
        if self._provider is None:
            self._provider = next(iter(SpeechServer._active_providers.values()))

        # Load the provider voices for this server
        if self._id != SpeechServer.DEFAULT_SERVER_ID:
            self._voices_id = self._provider.props.voices.connect(
                "items-changed",
                self.update_voices,
            )
            tokens = [
                "SPIEL: Connected voices signal with ID",
                self._voices_id,
                "for provider",
                self._id,
            ]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            self.update_voices(self._provider.props.voices)
        else:
            msg = "SPIEL: No voices signal connection for default server"
            debug.print_message(debug.LEVEL_INFO, msg, True)
            if len(self._speaker.props.providers) > 0:
                provider = self._speaker.props.providers[0]
                self.update_voices(provider.props.voices)

    def _create_utterance(self, text: str, acss: ACSS) -> Spiel.Utterance | None:
        return self._create_utterance_with_offsets(text, acss)[0]

    def _create_utterance_with_offsets(
        self,
        text: str,
        acss: ACSS,
    ) -> tuple[Spiel.Utterance | None, list[int] | None]:
        """Returns the utterance for text and the source offset of each character in it.

        The offsets are None when the utterance text is text itself.
        """

        default = self._default_voice
        pitch = self._get_pitch(acss.get(ACSS.AVERAGE_PITCH, default.get(ACSS.AVERAGE_PITCH, 5.0)))
        rate = self._get_rate(acss.get(ACSS.RATE, default.get(ACSS.RATE, 50)))
        volume = self._get_volume(acss.get(ACSS.GAIN, default.get(ACSS.GAIN, 5.0)))
        pitch_range = self._get_pitch_range(
            acss.get(ACSS.PITCH_RANGE, default.get(ACSS.PITCH_RANGE, 5.0)),
        )
        family = acss.get(ACSS.FAMILY, default.get(ACSS.FAMILY, VoiceFamily(None)))
        voice = self._get_voice(family)

        if voice is None:
            debug.print_message(debug.LEVEL_WARNING, "No available voices", True)
            return None, None

        is_ssml = text.startswith("<speak>") and text.endswith("</speak>")
        offsets = None
        if not is_ssml:
            builder = _SSMLBuilder(
                text,
                voice.props.features,
                pitch_range,
                self._get_punctuation_level(acss),
            )
            text, is_ssml, offsets = builder.build()

        language = self._get_utterance_language(voice, family)
        utterance = Spiel.Utterance(
            text=text,
            pitch=pitch,
            rate=rate,
            volume=volume,
            voice=voice,
            language=language,
            is_ssml=is_ssml,
        )
        # Like Speech Dispatcher's current synthesis voice and language, this is what was
        # last used.
        self._current_voice = voice
        self._current_language = language
        return utterance, offsets

    def _speak_utterance(self, utterance: Any, acss: ACSS) -> None:
        if not utterance:
            return

        self._apply_acss(acss)
        self._debug_spiel_values(f"Speaking '{utterance.props.text}' ")
        if self._speaker is not None:
            self._speaker.speak(utterance)

    def get_voice_families(self) -> list[speechserver.VoiceFamily]:
        return self._build_voice_families(self._current_voice_profiles)

    def speak_character(
        self,
        character: str,
        acss: ACSS | None = None,
        cap_style: CapitalizationStyle | None = None,
    ) -> None:
        debug.print_tokens(debug.LEVEL_INFO, ["SPIEL Character: '", character, "'"])

        if not acss:
            acss = ACSS(self._default_voice)

        family = acss.get(ACSS.FAMILY, self._default_voice.get(ACSS.FAMILY, VoiceFamily(None)))
        voice = self._get_voice(family)
        if voice is None:
            debug.print_message(debug.LEVEL_WARNING, "No available voices", True)
            return

        # As Speech Dispatcher does, don't let the synthesizer present capitalization of
        # its own when the style is none. The uppercase voice still applies.
        if cap_style == CapitalizationStyle.NONE:
            character = character.lower()
        elif cap_style == CapitalizationStyle.ICON:
            self._play_capitalization_icon(acss)

        features = voice.props.features
        escaped = _SSMLBuilder._ESCAPES.get(character, character)
        if features & Spiel.VoiceFeature.SSML_SAY_AS_CHARACTERS_GLYPHS:
            text = f'<say-as interpret-as="characters" format="glyphs">{escaped}</say-as>'
        elif features & Spiel.VoiceFeature.SSML_SAY_AS_CHARACTERS:
            text = f'<say-as interpret-as="characters">{escaped}</say-as>'
        else:
            text = ""

        if cap_style == CapitalizationStyle.SPELL:
            # Speech Dispatcher asks the synthesizer to say "capital"; Spiel has no such
            # setting, so we say it ourselves.
            before, _, after = messages.CAPITAL_LETTER.partition("%s")
            if text:
                text = f"<speak>{xml_escape(before)}{text}{xml_escape(after)}</speak>"
            else:
                text = messages.CAPITAL_LETTER % character
        elif text:
            text = f"<speak>{text}</speak>"
        else:
            text = character

        utterance = self._create_utterance(text, acss)
        self._speak_utterance(utterance, acss)

    def _play_capitalization_icon(self, acss: ACSS) -> None:
        """Plays a short tone before a capital letter, as Speech Dispatcher's "icon" does."""

        gain = acss.get(ACSS.GAIN, self._default_voice.get(ACSS.GAIN, 10.0))
        volume = self._CAPITALIZATION_ICON_VOLUME * max(0.0, min(1.0, gain / 10.0))
        tone = sound.Tone(
            self._CAPITALIZATION_ICON_DURATION,
            self._CAPITALIZATION_ICON_FREQUENCY,
            volume,
        )
        sound.get_player().play(tone, interrupt=True)

    def _get_capitalization_style_for(self, character: str) -> CapitalizationStyle | None:
        """Returns the style applied to character when it is not spoken as a character."""

        # Speech Dispatcher applies the icon style to everything it speaks, but the spell
        # style only to characters, which is done via speak_character().
        if (
            character.isupper()
            and character.isalpha()
            and self._current_capitalization_style == CapitalizationStyle.ICON.value
        ):
            return CapitalizationStyle.ICON
        return None

    def update_capitalization_style(self, style: str) -> None:
        """Updates the capitalization style used by the speech server."""

        self._current_capitalization_style = style

    def speak_key_event(self, event: input_event.KeyboardEvent, acss: ACSS | None = None) -> None:
        """Speaks event."""

        event_string = event.get_key_name()
        locking_state_string = event.get_locking_state_string()
        event_string = f"{event_string} {locking_state_string}".strip()
        if len(event_string) == 1:
            tokens = ["SPIEL: Speaking '", event_string, "' as key"]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            self._apply_acss(acss)
            cap_style = self._get_capitalization_style_for(event_string)
            self.speak_character(event_string, acss, cap_style)
        else:
            tokens = ["SPIEL: Speaking '", event_string, "' as string"]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            self.speak(event_string, acss=acss)

    def speak(self, text: str | None = None, acss: ACSS | None = None) -> None:
        if not text:
            return

        if not acss:
            acss = ACSS(self._default_voice)

        if len(text) == 1:
            tokens = ["SPIEL: Speaking '", text, "' as char"]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            self._apply_acss(acss)
            self.speak_character(text, acss, self._get_capitalization_style_for(text))
        else:
            tokens = ["SPIEL: Speaking '", text, "' as string"]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            utterance = self._create_utterance(text, acss)
            self._speak_utterance(utterance, acss)

    def say_all(
        self,
        utterance_iterator: Iterator[tuple[speechserver.SayAllContext, dict[str, Any]]],
        progress_callback: Callable[[speechserver.SayAllContext, int], None],
    ) -> None:
        """Iterates through the given utterance_iterator, speaking each utterance."""

        try:
            context, acss_data = next(utterance_iterator)
        except StopIteration:
            return

        # Convert dict to ACSS if needed for compatibility with speech generation system
        acss = ACSS(acss_data) if isinstance(acss_data, dict) else acss_data
        spiel_utterance, offsets = self._create_utterance_with_offsets(context.utterance, acss)
        if not spiel_utterance or self._speaker is None:
            return

        handlers: list[int] = []

        def _disconnect(speaker: Any) -> None:
            for handler in handlers:
                speaker.disconnect(handler)
            handlers.clear()

        def _report(start: int | None = None, end: int | None = None) -> None:
            # Like Speech Dispatcher's index marks, offsets in the utterance are relative to
            # where the utterance starts in the text being read.
            if start is None:
                context.current_offset = context.start_offset
                context.current_end_offset = None
            else:
                context.current_offset = context.start_offset + start
                context.current_end_offset = context.start_offset + end if end is not None else None
            progress_callback(context.copy(), speechserver.SayAllContext.PROGRESS)

        def _report_range(start: int, end: int) -> None:
            source_start, source_end = _SSMLBuilder.to_source_range(offsets, start, end)
            _report(source_start, source_end)

        def _utterance_started(_speaker, utterance):
            debug.print_tokens(debug.LEVEL_INFO, ["SPIEL: Say All started:", utterance.props.text])
            if utterance == spiel_utterance:
                _report()

        def _utterance_finished(speaker, utterance):
            debug.print_tokens(debug.LEVEL_INFO, ["SPIEL: Say All finished:", utterance.props.text])
            if utterance == spiel_utterance:
                _disconnect(speaker)
                context.current_offset = context.end_offset
                context.current_end_offset = None
                progress_callback(context.copy(), speechserver.SayAllContext.COMPLETED)
                self.say_all(utterance_iterator, progress_callback)

        def _utterance_interrupted(speaker, utterance, *_args):
            debug.print_tokens(debug.LEVEL_INFO, ["SPIEL: Say All stopped:", utterance.props.text])
            if utterance == spiel_utterance:
                _disconnect(speaker)
                progress_callback(context.copy(), speechserver.SayAllContext.INTERRUPTED)

        def _mark_reached(_speaker, utterance, name):
            debug.print_tokens(debug.LEVEL_INFO, ["SPIEL: Say All mark reached:", name])
            if utterance != spiel_utterance or not name:
                return
            start, _, end = name.partition(":")
            try:
                _report(int(start), int(end) if end else None)
            except ValueError:
                _report()

        def _range_started(_speaker, utterance, start, end):
            debug.print_tokens(debug.LEVEL_INFO, ["SPIEL: Say All range:", start, "-", end])
            if utterance == spiel_utterance:
                _report_range(start, end)

        features = spiel_utterance.props.voice.props.features
        signals: list[tuple[str, Callable[..., None]]] = [
            ("utterance-started", _utterance_started),
            ("utterance-finished", _utterance_finished),
            ("utterance-canceled", _utterance_interrupted),
            ("utterance-error", _utterance_interrupted),
        ]

        # Use the finest-grained progress the voice reports. Marks are words we numbered
        # ourselves; word, sentence, and range events give offsets into the utterance text.
        if features & Spiel.VoiceFeature.EVENTS_SSML_MARK:
            signals.append(("mark-reached", _mark_reached))
        elif features & Spiel.VoiceFeature.EVENTS_WORD:
            signals.append(("word-started", _range_started))
        elif features & Spiel.VoiceFeature.EVENTS_RANGE:
            signals.append(("range-started", _range_started))
        elif features & Spiel.VoiceFeature.EVENTS_SENTENCE:
            signals.append(("sentence-started", _range_started))

        handlers.extend(self._speaker.connect(name, handler) for name, handler in signals)
        self._speak_utterance(spiel_utterance, acss)

    def _maybe_shutdown(self) -> bool:
        # If we're not the last speaker, don't shut down.
        if len(SpeechServer._active_servers) > 1:
            return False

        # If there's not a default speaker, there's nothing we can do.
        if SpeechServer.DEFAULT_SPEAKER is None:
            return True

        # Don't immediately cut off speech.
        for _ in range(200):
            try:
                if not SpeechServer.DEFAULT_SPEAKER.props.speaking:
                    SpeechServer.DEFAULT_SPEAKER.pause()
                    break
            except (AttributeError, TypeError):
                break
            time.sleep(0.01)

        SpeechServer.DEFAULT_SPEAKER = None
        return True

    def stop(self) -> None:
        if self._speaker is not None:
            self._speaker.cancel()

    def shutdown(self) -> None:
        tokens: list[Any] = [
            "SPIEL: Shutting down server",
            self._id,
            ", voices_id:",
            self._voices_id,
        ]
        debug.print_tokens(debug.LEVEL_INFO, tokens, True)
        if self._id != SpeechServer.DEFAULT_SERVER_ID and self._voices_id is not None:
            try:
                self._provider.props.voices.disconnect(self._voices_id)
                tokens = ["SPIEL: Successfully disconnected voices signal", self._voices_id]
                debug.print_tokens(debug.LEVEL_INFO, tokens, True)
                self._voices_id = None
            except Exception as error:
                tokens = [
                    "SPIEL: Error disconnecting voices signal",
                    self._voices_id,
                    ":",
                    error,
                ]
                debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
                self._voices_id = None
        self._maybe_shutdown()
        if self._id in SpeechServer._active_servers:
            del SpeechServer._active_servers[self._id]

    def reset(self) -> None:
        if self._speaker is not None:
            self._speaker.cancel()
        if self._id != SpeechServer.DEFAULT_SERVER_ID and self._voices_id is not None:
            try:
                self._provider.props.voices.disconnect(self._voices_id)
                self._voices_id = None
            except Exception as error:
                tokens = ["SPIEL: Error disconnecting voices signal in reset:", error]
                debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
                self._voices_id = None
        self._init()
        if self._provider is not None:
            systemd.get_manager().set_status("Speech", "reconnected")
        else:
            systemd.get_manager().set_status("Speech", "not connected")

    def get_voice_families_for_language(
        self,
        language: str,
        dialect: str = "",
        variant: str | None = None,
        maximum: int | None = None,
    ) -> list[tuple[str, str, str | None]]:
        """Returns the families for language available in the current synthesizer."""

        if not language:
            language, dialect = self._get_language_and_dialect(None)

        target_language, target_dialect = self._normalized_language_and_dialect(language, dialect)
        candidates, fallbacks = self._filter_voices_for_language(
            self._current_voice_profiles,
            target_language,
            target_dialect,
            variant=variant,
            maximum=maximum,
        )
        if not candidates and fallbacks:
            return fallbacks
        return candidates

    def get_output_module(self) -> str:
        """Returns the id of the provider this speech server is using."""

        # Like Speech Dispatcher's module names, this must be an id set_output_module() and
        # list_output_modules() understand; get_info() has the provider's display name.
        if self._provider is not None:
            return self._provider.props.well_known_name

        return ""

    def is_responsive(self, timeout: float = 2.0) -> bool:
        """Returns True if the provider answers a D-Bus ping within timeout seconds."""

        # Like Speech Dispatcher's probe, this is a round trip to the process doing the
        # synthesis. Providers are D-Bus activatable, so one which has exited is restarted.
        if self._speaker is None or self._provider is None:
            return False

        name = self._provider.props.well_known_name
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            bus.call_sync(
                name,
                "/",
                "org.freedesktop.DBus.Peer",
                "Ping",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                int(timeout * 1000),
                None,
            )
        except GLib.Error as error:
            tokens = [self._LOG_PREFIX, ": Provider", name, "is not responsive:", error.message]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
            return False

        return True

    def list_output_modules(self) -> tuple[str, ...]:
        """Returns the ids of the available providers."""

        return tuple(SpeechServer._active_providers)

    def set_output_module(self, module_id: str) -> None:
        """Set the speech output module to the specified provider."""

        if module_id not in SpeechServer._active_providers:
            tokens: list[Any] = ["SPIEL:", module_id, "is not in", SpeechServer._active_providers]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            return

        if self._id == module_id:
            tokens = ["SPIEL: Already using provider", module_id]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            return

        if self._id and self._id != SpeechServer.DEFAULT_SERVER_ID and self._voices_id is not None:
            try:
                self._provider.props.voices.disconnect(self._voices_id)
                self._voices_id = None
                tokens = ["SPIEL: Disconnected voices signal for old provider", self._id]
                debug.print_tokens(debug.LEVEL_INFO, tokens, True)
            except Exception as error:
                tokens = ["SPIEL: Error disconnecting voices signal:", error]
                debug.print_tokens(debug.LEVEL_WARNING, tokens, True)

        old_id = self._id
        self._id = module_id
        self._provider = SpeechServer._active_providers.get(self._id)
        if self._provider is None:
            self._provider = next(iter(SpeechServer._active_providers.values()))

        if old_id in SpeechServer._active_servers:
            del SpeechServer._active_servers[old_id]
        SpeechServer._active_servers[self._id] = self

        if self._id != SpeechServer.DEFAULT_SERVER_ID:
            self._voices_id = self._provider.props.voices.connect(
                "items-changed",
                self.update_voices,
            )
            tokens = [
                "SPIEL: Connected voices signal with ID",
                self._voices_id,
                "for new provider",
                self._id,
            ]
            debug.print_tokens(debug.LEVEL_INFO, tokens, True)

        self.update_voices(self._provider.props.voices)
        self._default_voice_name = guilabels.SPEECH_DEFAULT_VOICE % SpeechServer._SERVER_NAMES.get(
            self._id,
            self._id,
        )

        tokens = ["SPIEL: Switched from", old_id, "to", self._id]
        debug.print_tokens(debug.LEVEL_INFO, tokens, True)

    def get_voice_family(self) -> VoiceFamily:
        """Returns the current voice family as a VoiceFamily dictionary."""

        voice_name = ""
        language = ""
        try:
            if self._current_voice:
                voice_name = self._current_voice.props.name
                languages = self._current_voice.props.languages
                language = self._current_language or (languages[0] if languages else "")
            else:
                voice_name = self._default_voice_name or "spiel-default"
        except (AttributeError, IndexError):
            voice_name = self._default_voice_name or "spiel-default"

        lang_parts = language.partition("-")
        lang = lang_parts[0]
        dialect = lang_parts[2]
        return speechserver.VoiceFamily(
            {
                speechserver.VoiceFamily.NAME: voice_name,
                speechserver.VoiceFamily.LANG: lang,
                speechserver.VoiceFamily.DIALECT: dialect,
                speechserver.VoiceFamily.VARIANT: None,
            },
        )

    def _match_voice(self, voice: Any, voice_name: str, language: str) -> str | None:
        """Check if voice matches the requested name/language. Returns match type or None."""

        try:
            if voice.props.name != voice_name:
                return None
            if not language or (language in voice.props.languages):
                return "exact"
            return "partial"
        except AttributeError as error:
            tokens = ["SPIEL: Error accessing voice properties:", error]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
            return None

    def set_voice_family(self, family: VoiceFamily) -> None:
        """Sets the voice family to family VoiceFamily dictionary."""

        if not family:
            return

        voice_name = family.get(speechserver.VoiceFamily.NAME, "")
        language = family.get(speechserver.VoiceFamily.LANG, "")
        dialect = family.get(speechserver.VoiceFamily.DIALECT, "")
        if dialect:
            language = f"{language}-{dialect}" if language else dialect

        if not voice_name:
            return

        try:
            voices = self._provider.props.voices
        except AttributeError as error:
            tokens = ["SPIEL: Error getting voices from provider:", error]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
            return

        partial_matches = []
        for voice in voices:
            match = self._match_voice(voice, voice_name, language)
            if match == "exact":
                self._current_voice = voice
                return
            if match == "partial":
                partial_matches.append(voice)

        if partial_matches:
            tokens = [
                "SPIEL:",
                len(partial_matches),
                "partial matches found for voice '",
                voice_name,
                "'. Using the first (",
                partial_matches[0],
                ")",
            ]
            debug.print_tokens(debug.LEVEL_WARNING, tokens, True)
            self._current_voice = partial_matches[0]
