import json, subprocess, sys
import gi
gi.require_version("Spiel", "1.0")
from gi.repository import Spiel
from orca import spiel
from orca.speechserver import PunctuationStyle
truth = json.load(open("/srv/scratch/bench/results/speechd-punctuation.json"))
features = (Spiel.VoiceFeature.EVENTS_WORD | Spiel.VoiceFeature.SSML_SAY_AS_CHARACTERS
            | Spiel.VoiceFeature.SSML_PROSODY)
for text, levels in truth.items():
    print("=" * 100)
    print("TEXT:", text)
    for level, sd in levels.items():
        built, is_ssml, _ = spiel._SSMLBuilder(text, int(features), 0, PunctuationStyle[level.upper()]).build()
        ssml = built if is_ssml else "<speak>" + built.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") + "</speak>"
        ph = subprocess.run(["espeak-ng", "-q", "-m", "-x", ssml], capture_output=True, text=True, timeout=10).stdout.strip().replace("\n", " ")
        print(f"  {level:5} speechd: {sd[7:-8]}")
        print(f"  {'':5} spiel  : {built}")
        print(f"  {'':5} espeak : {ph}")
