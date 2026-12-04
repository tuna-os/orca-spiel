#!/usr/bin/env python3
"""Measures key/character echo latency and cancellation for Orca's speech backends.

Both backends play into the same PipeWire null sink; a parec process records the sink's
monitor and every 2.5 ms chunk is timestamped on arrival. Latency is measured from the
moment Orca's backend API is called to the first chunk whose peak exceeds a threshold.

Usage: latency.py speechdispatcherfactory|spiel [trials]
"""

from __future__ import annotations

import array
import json
import statistics
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib  # noqa: E402

from orca import debug  # noqa: E402

debug.debugLevel = debug.LEVEL_OFF if hasattr(debug, "LEVEL_OFF") else 100000

RATE = 48000
CHUNK_FRAMES = 120  # 2.5 ms
THRESHOLD = 300  # out of 32767


class Recorder(threading.Thread):
    """Reads the null sink monitor and records (arrival_time, peak) per chunk."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.chunks: list[tuple[float, int]] = []
        self.lock = threading.Lock()
        self.proc = subprocess.Popen(
            [
                "parec",
                "-d",
                "nullsink.monitor",
                "--raw",
                "--format=s16le",
                "--channels=1",
                f"--rate={RATE}",
                "--latency-msec=2",
                "--process-time-msec=1",
            ],
            stdout=subprocess.PIPE,
            bufsize=0,
        )

    def run(self) -> None:
        size = CHUNK_FRAMES * 2
        assert self.proc.stdout is not None
        while True:
            data = self.proc.stdout.read(size)
            if not data:
                return
            now = time.monotonic()
            samples = array.array("h", data[: len(data) - len(data) % 2])
            peak = max((abs(s) for s in samples), default=0)
            with self.lock:
                self.chunks.append((now, peak))

    def first_sound_after(self, t0: float) -> float | None:
        with self.lock:
            for t, peak in self.chunks:
                if t >= t0 and peak > THRESHOLD:
                    return t
        return None

    def silent_since(self, t0: float, window: float = 0.05) -> float | None:
        """Returns the start of the first window of silence after t0, if any."""

        with self.lock:
            chunks = [c for c in self.chunks if c[0] >= t0]
        start = None
        for t, peak in chunks:
            if peak > THRESHOLD:
                start = None
                continue
            if start is None:
                start = t
            if t - start >= window:
                return start
        return None

    def is_sounding(self, t0: float) -> bool:
        with self.lock:
            return any(peak > THRESHOLD for t, peak in self.chunks if t >= t0)


def pump(seconds: float) -> None:
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        time.sleep(0.0005)


def wait_for(predicate, timeout: float) -> bool:
    context = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while context.pending():
            context.iteration(False)
        if predicate():
            return True
        time.sleep(0.0005)
    return False


def summarize(values: list[float]) -> dict[str, float]:
    ms = sorted(v * 1000 for v in values)
    if not ms:
        return {"n": 0}
    return {
        "n": len(ms),
        "median_ms": round(statistics.median(ms), 1),
        "mean_ms": round(statistics.fmean(ms), 1),
        "p90_ms": round(ms[int(0.9 * (len(ms) - 1))], 1),
        "min_ms": round(ms[0], 1),
        "max_ms": round(ms[-1], 1),
    }


def main() -> None:
    factory = sys.argv[1]
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    module = __import__(f"orca.{factory}", fromlist=["SpeechServer"])
    from orca.acss import ACSS

    recorder = Recorder()
    recorder.start()
    server = module.SpeechServer.get_speech_server()
    assert server is not None, "no server"
    acss = ACSS({ACSS.RATE: 50, ACSS.GAIN: 10})
    server.set_default_voice(dict(acss))
    import os
    sink_desc = os.environ.get("SPIEL_SINK")
    if sink_desc and factory == "spiel":
        from gi.repository import Gst
        Gst.init(None)
        server._speaker.props.sink = Gst.parse_bin_from_description(sink_desc, True) if " " in sink_desc or "!" in sink_desc else Gst.parse_launch(sink_desc)

    # Warm up: the first utterance spawns modules/providers.
    for _ in range(3):
        server.speak("warm up", acss)
        pump(1.5)

    class Key:
        def __init__(self, name: str) -> None:
            self.name = name

        def get_key_name(self) -> str:
            return self.name

        def get_locking_state_string(self) -> str:
            return ""

    results: dict[str, list[float]] = {"key_echo": [], "char_echo": [], "cancel": [], "interrupt_end": [], "interrupt_onset": [], "interrupt_lost": []}
    letters = "abcdefghijklmnopqrstuvwxyz"
    for i in range(trials):
        letter = letters[i % len(letters)]

        # Key echo: what typing echo does for a printable key.
        wait_for(lambda: recorder.silent_since(time.monotonic() - 0.1, 0.08) is not None, 2)
        server.stop()
        t0 = time.monotonic()
        server.speak_key_event(Key(letter), acss)
        if wait_for(lambda: recorder.first_sound_after(t0) is not None, 2):
            results["key_echo"].append(recorder.first_sound_after(t0) - t0)
        pump(0.6)

        # Character echo: what caret navigation does.
        wait_for(lambda: recorder.silent_since(time.monotonic() - 0.1, 0.08) is not None, 2)
        server.stop()
        t0 = time.monotonic()
        server.speak_character(letter.upper() if i % 2 else letter, acss)
        if wait_for(lambda: recorder.first_sound_after(t0) is not None, 2):
            results["char_echo"].append(recorder.first_sound_after(t0) - t0)
        pump(0.6)

        # Cancellation: start a long sentence, then stop() as a key press would.
        server.speak("The quick brown fox jumps over the lazy dog, again and again and again.", acss)
        ts = time.monotonic()
        if not wait_for(lambda: recorder.first_sound_after(ts) is not None, 2):
            continue
        pump(0.4)
        t0 = time.monotonic()
        server.stop()
        if wait_for(lambda: recorder.silent_since(t0, 0.05) is not None, 3):
            results["cancel"].append(recorder.silent_since(t0, 0.05) - t0)

        # Interrupt: long sentence, then stop() + key echo in the same call sequence.
        server.speak("Pack my box with five dozen liquor jugs, again and again and again.", acss)
        ts = time.monotonic()
        if not wait_for(lambda: recorder.first_sound_after(ts) is not None, 2):
            continue
        pump(0.4)
        t0 = time.monotonic()
        server.stop()
        server.speak_key_event(Key(letter), acss)
        pump(1.5)
        with recorder.lock:
            after = [c for c in recorder.chunks if c[0] >= t0]
        sounding = [t for t, peak in after if peak > THRESHOLD]
        if not sounding:
            results["interrupt_lost"].append(1.0)
            continue
        results["interrupt_end"].append(sounding[-1] - t0)
        # Onset of the new key: first sound after the old audio fell silent for 20 ms.
        silent_start = None
        onset = None
        for t, peak in after:
            if peak > THRESHOLD:
                if silent_start is not None and t - silent_start >= 0.02:
                    onset = t
                    break
                silent_start = None
            elif silent_start is None:
                silent_start = t
        if onset is not None:
            results["interrupt_onset"].append(onset - t0)

    out = {name: summarize(values) for name, values in results.items()}
    out["backend"] = factory
    print(json.dumps(out, indent=1))
    server.shutdown()
    recorder.proc.terminate()


if __name__ == "__main__":
    main()
