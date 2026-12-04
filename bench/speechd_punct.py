import json, re, subprocess, sys, time, os, glob
import speechd
CORPUS = [
    "Hello, world. How are you? Fine!",
    "Email me at user@example.com (or not).",
    "Price: $5.99 & 10% off; see #3 / page 4 - done",
    "Don't say \"quote\" [bracket] {brace} under_score back\\slash ~tilde ^caret |bar `grave",
    "Wait... really? Yes; it's 3.14 and -5.",
    "a+b=c, x*y<z>w",
]
logdir = "/tmp/sdlog"
c = speechd.SSIPClient("probe")
c.set_output_module("espeak-ng")
c.set_language("en")
c.set_data_mode(speechd.DataMode.SSML)
modes = {"none": speechd.PunctuationMode.NONE, "some": speechd.PunctuationMode.SOME,
         "most": speechd.PunctuationMode.MOST, "all": speechd.PunctuationMode.ALL}
for name, mode in modes.items():
    c.set_punctuation(mode)
    for text in CORPUS:
        c.speak("<speak>" + text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") + "</speak>")
        time.sleep(0.3)
        c.cancel()
c.close()
time.sleep(0.5)
log = open(glob.glob(logdir + "/speech-dispatcher.log")[0], errors="replace").read()
afters = re.findall(r"after: \|(.*?)\|\n", log)
i = 0
result = {}
for name in modes:
    for text in CORPUS:
        result.setdefault(text, {})[name] = afters[i] if i < len(afters) else None
        i += 1
print(json.dumps(result, indent=1, ensure_ascii=False))
