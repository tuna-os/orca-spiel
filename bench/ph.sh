#!/bin/bash
# Prints espeak-ng phonemes for each SSML argument.
for s in "$@"; do printf '%-70s => ' "$s"; timeout 10 espeak-ng -q -x -m "<speak>$s</speak>" </dev/null | tr '\n' ' '; echo; done
