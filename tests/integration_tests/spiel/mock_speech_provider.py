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

"""A Speech Provider which records what it is asked to say, for testing the Spiel backend.

Usage: mock_speech_provider.py LOG_FILE

It owns org.gnome.Orca.Test.Speech.Provider on the session bus. Each Synthesize() call is
appended to LOG_FILE as a line of JSON. The audio is silence, 20 ms per word, and, like
eSpeak's provider, word events are character offsets into the text as given, markup
included. The "marks" voice instead reports the SSML marks it is given.
"""

from __future__ import annotations

import json
import re
import sys
import threading

import gi

gi.require_version("SpeechProvider", "1.0")
from gi.repository import Gio, GLib, SpeechProvider

NAME = "org.gnome.Orca.Test.Speech.Provider"
PATH = "/org/gnome/Orca/Test/Speech/Provider"
RATE = 22050
FORMAT = f"audio/x-spiel,format=S16LE,channels=1,rate={RATE}"
WORD_AUDIO = b"\0\0" * (RATE // 50)

Feature = SpeechProvider.VoiceFeature
ESPEAK_LIKE = (
    Feature.EVENTS_WORD
    | Feature.EVENTS_SENTENCE
    | Feature.SSML_SAY_AS_CHARACTERS
    | Feature.SSML_SAY_AS_CHARACTERS_GLYPHS
    | Feature.SSML_PROSODY
)
VOICES = [
    ("Multilingual", "multi", FORMAT, int(ESPEAK_LIKE), ["de", "en", "en-gb", "en-us", "fr"]),
    ("Marks", "marks", FORMAT, int(Feature.EVENTS_SSML_MARK), ["en"]),
    ("Plain", "plain", FORMAT, int(Feature.EVENTS_WORD), ["en", "it"]),
]

INTERFACE = """
<node>
  <interface name="org.freedesktop.Speech.Provider">
    <method name="Synthesize">
      <arg direction="in" type="h" name="pipe_fd"/>
      <arg direction="in" type="s" name="text"/>
      <arg direction="in" type="s" name="voice_id"/>
      <arg direction="in" type="d" name="pitch"/>
      <arg direction="in" type="d" name="rate"/>
      <arg direction="in" type="b" name="is_ssml"/>
      <arg direction="in" type="s" name="language"/>
    </method>
    <property name="Voices" type="a(ssstas)" access="read"/>
    <property name="Name" type="s" access="read"/>
  </interface>
</node>
"""

_MARKUP = re.compile(r"<[^>]*>")
_MARK = re.compile(r'<mark name="([^"]*)"\s*/>')


def _words(text: str, is_ssml: bool) -> list[tuple[int, int]]:
    """Returns the offsets of the words in text, skipping markup if it is SSML."""

    hidden = _MARKUP.sub(lambda match: " " * len(match.group()), text) if is_ssml else text
    return [(match.start(), match.end()) for match in re.finditer(r"\S+", hidden)]


def _synthesize(fd: int, text: str, voice_id: str, is_ssml: bool) -> None:
    writer = SpeechProvider.StreamWriter.new(fd)
    writer.send_stream_header()
    if voice_id == "marks":
        for match in _MARK.finditer(text):
            writer.send_event(SpeechProvider.EventType.MARK, 0, 0, match.group(1))
            writer.send_audio(WORD_AUDIO)
    else:
        for start, end in _words(text, is_ssml):
            writer.send_event(SpeechProvider.EventType.WORD, start, end, "")
            writer.send_audio(WORD_AUDIO)
    writer.close()


def main() -> None:
    """Serves the provider until killed."""

    log = open(sys.argv[1], "a", encoding="utf-8")  # noqa: SIM115
    node = Gio.DBusNodeInfo.new_for_xml(INTERFACE)

    def on_method_call(_connection, _sender, _path, _iface, method, params, invocation):
        if method != "Synthesize":
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        handle, text, voice_id, pitch, rate, is_ssml, language = params.unpack()
        fd = invocation.get_message().get_unix_fd_list().get(handle)
        record = {
            "text": text,
            "voice": voice_id,
            "pitch": pitch,
            "rate": rate,
            "is_ssml": is_ssml,
            "language": language,
        }
        log.write(json.dumps(record) + "\n")
        log.flush()
        threading.Thread(target=_synthesize, args=(fd, text, voice_id, is_ssml)).start()
        invocation.return_value(None)

    def on_get_property(_connection, _sender, _path, _iface, name):
        if name == "Name":
            return GLib.Variant("s", "Orca Test Provider")
        return GLib.Variant("a(ssstas)", VOICES)

    def on_bus_acquired(connection, _name):
        connection.register_object(PATH, node.interfaces[0], on_method_call, on_get_property)

    Gio.bus_own_name(Gio.BusType.SESSION, NAME, 0, on_bus_acquired, None, None)
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
