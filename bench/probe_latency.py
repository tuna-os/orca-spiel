import sys, time, statistics, gi
gi.require_version("Spiel", "1.0"); gi.require_version("Gst", "1.0")
from gi.repository import Spiel, GLib, Gst
Gst.init(None)
speaker = Spiel.Speaker.new_sync(None)
mode = sys.argv[1]
if mode == "fakesink":
    sink = Gst.ElementFactory.make("fakesink"); sink.props.signal_handoffs = True; sink.props.sync = False
    first = {}
    def handoff(s, buf, pad):
        if "t" not in first:
            ok, info = buf.map(Gst.MapFlags.READ)
            if any(info.data[i] not in (0, 255) for i in range(0, min(len(info.data), 4000), 2)):
                first["t"] = time.monotonic()
            buf.unmap(info)
    sink.connect("handoff", handoff)
    speaker.props.sink = sink
voice = speaker.props.providers[0].props.voices[0]
ctx = GLib.MainContext.default()
def pump(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        while ctx.pending(): ctx.iteration(False)
        time.sleep(0.0005)
started = {}
speaker.connect("utterance-started", lambda *a: started.setdefault("t", time.monotonic()))
res = []; res_started = []
for i in range(15):
    first = first if mode == "fakesink" else {}
    first.clear(); started.clear()
    t0 = time.monotonic()
    speaker.speak(Spiel.Utterance(text="k", voice=voice, language="en"))
    pump(0.8)
    if "t" in first: res.append((first["t"] - t0) * 1000)
    if "t" in started: res_started.append((started["t"] - t0) * 1000)
print(mode, "first-buffer median", statistics.median(res) if res else None, "started median", statistics.median(res_started) if res_started else None)
print([round(r) for r in res])
