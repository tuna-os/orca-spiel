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

# pylint: disable=import-outside-toplevel,protected-access,redefined-outer-name

"""Tests the Spiel backend with libspiel and a Speech Provider on a private session bus."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi
import pytest

from tests.integration_tests.gsettings_fixtures import _inject_generated_module_stubs

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

Gst.init(None)


def _missing_requirement() -> str:
    """Returns why these tests cannot run here, or an empty string if they can."""

    try:
        gi.require_version("Spiel", "1.0")
        gi.require_version("SpeechProvider", "1.0")
    except ValueError as error:
        return f"Spiel is not installed: {error}"
    if shutil.which("dbus-daemon") is None:
        return "dbus-daemon is not installed"
    if Gst.ElementFactory.find("autoaudiosink") is None:
        # libspiel creates its speaker with this sink, even if it is replaced.
        return "GStreamer's autoaudiosink (Good Plug-ins) is not installed"
    return ""


# Skipping the tests, rather than the module, lets the test run exit successfully.
_MISSING = _missing_requirement()
pytestmark = pytest.mark.skipif(bool(_MISSING), reason=_MISSING)

PROVIDER = "org.gnome.Orca.Test.Speech.Provider"
BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={directory}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def wait_for(predicate: Callable[[], Any], timeout: float = 5.0) -> Any:
    """Runs the main loop until predicate returns something truthy, or the timeout."""

    context = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        if result := predicate():
            return result
        time.sleep(0.005)
    return predicate()


@pytest.fixture(scope="module")
def provider_log() -> Iterator[Path]:
    """Starts a private session bus with the mock provider; yields the provider's log."""

    directory = Path(tempfile.mkdtemp(prefix="orca-spiel-"))
    config = directory / "bus.conf"
    config.write_text(BUS_CONFIG.format(directory=directory), encoding="utf-8")
    daemon = subprocess.Popen(
        ["dbus-daemon", "--nofork", "--print-address=1", f"--config-file={config}"],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert daemon.stdout is not None
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = daemon.stdout.readline().strip()
    log = directory / "provider.log"
    provider = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("mock_speech_provider.py")), str(log)],
    )
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def has_owner() -> bool:
        reply = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (PROVIDER,)),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )
        return bool(reply.unpack()[0])

    assert wait_for(has_owner, 10), "The mock provider did not start"
    yield log
    provider.kill()
    daemon.kill()
    provider.wait()
    daemon.wait()
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def server(provider_log: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Returns the default Spiel server, speaking to a sink which plays in real time."""

    _inject_generated_module_stubs()
    from orca import speechserver, spiel

    monkeypatch.setattr(spiel.SpeechServer, "DEFAULT_SPEAKER", None)
    monkeypatch.setattr(spiel.SpeechServer, "_active_providers", {})
    monkeypatch.setattr(speechserver.SpeechServer, "_active_servers", {})
    instance = spiel.SpeechServer.get_speech_server()
    assert instance is not None
    sink = Gst.ElementFactory.make("fakesink")
    sink.props.sync = True
    spiel.SpeechServer.DEFAULT_SPEAKER.props.sink = sink
    provider_log.write_text("", encoding="utf-8")
    yield instance
    instance.stop()
    wait_for(lambda: not spiel.SpeechServer.DEFAULT_SPEAKER.props.speaking, 2)
    instance.shutdown()


def requests(log: Path, count: int = 1) -> list[dict[str, Any]]:
    """Waits for the provider to have been asked to synthesize count times."""

    def read() -> list[dict[str, Any]]:
        lines = log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines] if len(lines) >= count else []

    result = wait_for(read)
    assert result, f"The provider got fewer than {count} requests"
    return result


def family(name: str = "Multilingual", lang: str = "en", dialect: str = "") -> dict[str, Any]:
    """Returns an ACSS with the given voice family."""

    from orca.acss import ACSS
    from orca.speechserver import VoiceFamily

    return ACSS(
        {
            ACSS.FAMILY: VoiceFamily(
                {VoiceFamily.NAME: name, VoiceFamily.LANG: lang, VoiceFamily.DIALECT: dialect},
            ),
        },
    )


@pytest.mark.parametrize(
    ("lang", "dialect", "expected_voice", "expected_language"),
    [("fr", "", "multi", "fr"), ("en", "gb", "multi", "en-gb"), ("it", "", "plain", "it")],
)
def test_language_reaches_provider(
    server, provider_log, lang, dialect, expected_voice, expected_language
):
    """The voice and language chosen for a family are what the provider is asked to use."""

    server.speak("Bonjour tout le monde", family(name="", lang=lang, dialect=dialect))
    request = requests(provider_log)[-1]
    assert (request["voice"], request["language"]) == (expected_voice, expected_language)


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("none", "user example com"),
        ("some", 'user <say-as interpret-as="characters">@</say-as> example'),
        ("all", 'com <say-as interpret-as="characters">.</say-as> </speak>'),
    ],
)
def test_punctuation_level_reaches_provider(server, provider_log, level, expected):
    """The provider gets the text as Speech Dispatcher's symbol pre-processing would make it."""

    from orca.speechserver import PunctuationStyle

    server.update_punctuation_level(PunctuationStyle[level.upper()])
    server.speak("Mail user@example.com.", family())
    assert expected in requests(provider_log)[-1]["text"]


def test_pitch_range_reaches_provider(server, provider_log):
    """The pitch range is sent as SSML prosody."""

    from orca.acss import ACSS

    acss = family()
    acss[ACSS.PITCH_RANGE] = 8.0
    server.speak("Hello there", acss)
    request = requests(provider_log)[-1]
    assert request["is_ssml"]
    assert '<prosody range="+60%">Hello there</prosody>' in request["text"]


def test_capitalization_spell_reaches_provider(server, provider_log):
    """The spell style says "capital" before the letter's name."""

    from orca.speechserver import CapitalizationStyle

    server.speak_character("Q", family(), CapitalizationStyle.SPELL)
    text = requests(provider_log)[-1]["text"]
    assert text.startswith("<speak>capital <say-as interpret-as=")
    assert ">Q</say-as>" in text


def run_say_all(server: Any, chunks: list[tuple[str, int]], acss: Any) -> list[tuple]:
    """Runs Say All over chunks of (text, start offset) until it completes or stops."""

    from orca.speechserver import SayAllContext

    reports: list[tuple] = []

    def callback(context: SayAllContext, progress_type: int) -> None:
        reports.append((progress_type, context.current_offset, context.current_end_offset))

    contexts = [SayAllContext(None, text, start, start + len(text)) for text, start in chunks]
    server.say_all(iter((context, acss) for context in contexts), callback)
    wait_for(lambda: sum(r[0] != SayAllContext.PROGRESS for r in reports) == len(chunks), 10)
    return reports


@pytest.mark.parametrize("pitch_range", [5.0, 9.0])
def test_say_all_reports_word_offsets(server, provider_log, pitch_range):
    """Say All progress follows the words spoken, in document offsets."""

    from orca.acss import ACSS
    from orca.speechserver import PunctuationStyle, SayAllContext

    server.update_punctuation_level(PunctuationStyle.SOME)
    acss = family()
    acss[ACSS.PITCH_RANGE] = pitch_range
    reports = run_say_all(server, [("One two@three four.", 10), ("Five six", 30)], acss)
    words = [(start, end) for kind, start, end in reports if end is not None]
    # The provider reports the name of the "@" as a word of its own.
    assert words == [(10, 13), (14, 17), (17, 18), (18, 23), (24, 29), (30, 34), (35, 38)]
    completed = [r for r in reports if r[0] == SayAllContext.COMPLETED]
    assert completed == [(SayAllContext.COMPLETED, 29, None), (SayAllContext.COMPLETED, 38, None)]
    assert len(requests(provider_log, 2)) == 2


@pytest.mark.xfail(
    reason="libspiel reads a mark's name from 'name' but its source posts 'mark_name'",
    strict=False,
)
def test_say_all_reports_marks(server):
    """With a voice reporting SSML marks, progress comes from Orca's own marks."""

    reports = run_say_all(server, [("alpha beta gamma", 100)], family(name="Marks"))
    words = [(start, end) for _kind, start, end in reports if end is not None]
    assert words == [(100, 105), (106, 110), (111, 116)]


def test_stop_interrupts_say_all(server, provider_log):
    """Stopping reports the interruption at the last word, and nothing more is spoken."""

    from orca.speechserver import SayAllContext

    text = " ".join(f"word{i}" for i in range(100))
    reports: list[tuple] = []

    def callback(context: SayAllContext, progress_type: int) -> None:
        reports.append((progress_type, context.current_offset))

    contexts = [SayAllContext(None, text, 0, len(text)), SayAllContext(None, "next", 600, 604)]
    server.say_all(iter((context, family()) for context in contexts), callback)
    assert wait_for(lambda: len(reports) > 5)
    server.stop()
    assert wait_for(lambda: reports[-1][0] == SayAllContext.INTERRUPTED)
    assert 0 < reports[-1][1] < len(text)
    wait_for(lambda: False, 0.3)
    assert len(requests(provider_log)) == 1


def test_synthesizers(server):
    """The provider is listed by id, reported as current, and has a name to present."""

    assert PROVIDER in server.list_output_modules()
    assert server.get_output_module() == PROVIDER
    assert server.get_output_module_name(PROVIDER) == "Orca Test Provider"
    servers = server.get_speech_servers()
    assert [s.get_info() for s in servers][-1] == ["Orca Test Provider", PROVIDER]


def test_voice_families(server):
    """Each voice is offered for each of its languages."""

    families = {(f["name"], f["lang"], f["dialect"]) for f in server.get_voice_families()}
    assert {
        ("Multilingual", "fr", ""),
        ("Multilingual", "en", "gb"),
        ("Plain", "it", ""),
    } <= families
    assert [voice[0] for voice in server.get_voice_families_for_language("it")] == ["Plain"]


def test_is_responsive(server):
    """A stopped provider is reported as not responsive within the timeout."""

    pid = int(subprocess.check_output(["pgrep", "-f", "mock_speech_provider.py"]).split()[0])
    assert server.is_responsive()
    os.kill(pid, signal.SIGSTOP)
    try:
        start = time.monotonic()
        assert not server.is_responsive(timeout=0.5)
        assert time.monotonic() - start < 2
    finally:
        os.kill(pid, signal.SIGCONT)
    assert server.is_responsive()
