# Spiel backend parity with Speech Dispatcher

This branch, `spiel-parity`, carries a patch series for GNOME Orca that brings the
experimental Spiel speech backend (`src/orca/spiel.py`) to parity with the Speech
Dispatcher backend (`src/orca/speechdispatcherfactory.py`).

**It has not been submitted to GNOME.** Posting it to gitlab.gnome.org is the owner's
call.

**Submission status (2026-12-13, James's call):** the GNOME Orca issue is to be
filed with the patch-06 design question front and centre, then MR 1 (patches
01–03, build + language) opens while that discussion runs. Patch 06
(punctuation) is **opt-in, not a default**: under the GNOME-ahead policy (ship
what is already shipping or confirmed in GNOME; concepts go opt-in), it is
concept-stage — Spiel has no punctuation concept, and the maintainer previously
removed Orca's own symbol tables — so it is sequenced as its own MR (MR 6)
alone, only after the design question is answered. The other 10 patches are
parity with shipping Speech Dispatcher behaviour and proceed as planned. Below is a description ready to paste into a merge request, followed by the
rationale for each commit and what Spiel itself still needs.

- Upstream base: Orca `main` at `074b00109` ("Integration Tests: Fix a CI failure").
- Series: `main..spiel-parity-series` (12 commits, tip `c3528f6cc`, tagged `spiel-parity-series`). The final
  commit on this branch, which adds this file and `patches/`, is not part of it.
- `patches/main/`: `git format-patch` of the series against `main`.
- `patches/gnome-51/`: the same series on Orca's `gnome-51` branch (51.2), which is what
  Ohio's gnome-build-meta junction (`gnome-51`) builds. Only the last patch differed
  (a conflict in `tests/meson.build`). The branch `spiel-parity-gnome-51` has it; it
  passes the unit and `spiel` suites, ruff, and mypy on its own.
- `bench/`: the latency benchmark and punctuation-comparison scripts, and their raw
  results. They were run in Orca's CI container image with PipeWire, Speech Dispatcher
  0.12.1, libspiel 1.0.4, and speech-provider-espeak built from source
  (`N=30 bench/run_all_latency.sh`, inside `bench/session.sh`'s private session).

---

## Merge request description

**Title:** Spiel: Bring the Spiel backend to parity with Speech Dispatcher

The Spiel backend is still marked experimental, and several things Orca users rely on
with Speech Dispatcher were missing or wrong with it. This series fixes them. Where Spiel
has no equivalent, the backend does what Speech Dispatcher does on its side, and each
commit message names the Speech Dispatcher behaviour it matches.

What changes for users of the Spiel backend:

- **Language.** The utterance language is now passed to the provider, so eSpeak, whose
  voices each speak ~150 languages, no longer reads everything with English rules. This
  needs Spiel 1.0.2, which is the first release that forwards the language, so the
  minimum and the fallback wrap are updated (the wrap goes to 1.0.4).
- **Say All** tracks its position from the provider's word, sentence, and range events
  (or our own SSML marks), mapped back from the SSML to document offsets, so the caret is
  left on the last word spoken.
- **Punctuation level** (None/Some/Most/All, and the All override for code) behaves as
  Speech Dispatcher's symbol pre-processing does: a symbol is named at or above its
  level and removed below it, unless it is kept for prosody. The level of each symbol
  comes from Speech Dispatcher's (NVDA's) `symbols.dic`; the *name* comes from the voice
  via `<say-as interpret-as="characters">`, so it is in the language being spoken and
  Orca gains no symbol names to translate.
- **Capitalization style**: none lowercases the character, spell says "capital" before
  it (one new translatable string), and icon plays a short tone first.
- **Pitch range (inflection)** is applied with SSML `<prosody range>` on the same
  -100..100 scale Speech Dispatcher uses. For eSpeak this yields exactly the range
  Speech Dispatcher's eSpeak module sets.
- **Synthesizers**: `get_output_module()` returns the provider id that the synthesizer
  list and setter use, and `list_output_modules()` is implemented. Before this,
  Preferences always selected the first synthesizer, the `CurrentSynthesizer` D-Bus
  setter always failed, and cycling synthesizers did nothing. Preferences and the cycle
  command now show provider names ("eSpeak NG") rather than D-Bus names.
- **Health check**: `is_responsive()` pings the provider over D-Bus with the timeout, as
  the Speech Dispatcher backend's probe does.
- **Voices**: voice selection is by language and then name, as Speech Dispatcher does.
  It is indexed, which takes it from ~3 ms to microseconds per utterance with eSpeak's
  ~30,000 voice/language pairs, and building the voice list went from 0.7 s to 17 ms. A
  voice set over D-Bus no longer overrides voice types and language switching.
- **Build**: `meson setup --force-fallback-for=spiel -Dspiel=true` no longer fails
  without gi-docgen; libspeechprovider's docs and tests are turned off too.

Tests:

- `tests/unit_tests/test_spiel.py` (56 tests) covers each change against a recording
  stand-in for libspiel, including tests that mirror `test_speechdispatcherfactory.py`
  (e.g. the code punctuation override is scoped to its utterance).
- A new integration suite, `spiel` (`meson test --suite spiel`), drives the backend
  through the real libspiel against a mock Speech Provider on a private session bus. It
  runs in-process like the GSettings tests and is skipped without Spiel. One test, for
  SSML marks, is marked as an expected failure because of a libspiel bug (below).
- All existing unit tests pass, as do ruff, mypy, codespell, and
  `ci/check_orca_rules.py`.

Measured key and character echo latency with eSpeak (both backends playing to the same
PipeWire null sink; median, with p90 in brackets, over 30 trials):

| Measurement | Speech Dispatcher 0.12.1 | Spiel, Orca main | Spiel, this series |
|---|---|---|---|
| Key echo: `speak_key_event()` to first sound | 24 ms (68), n=30 | 46 ms (85), n=30 | 40 ms (80), n=30 |
| Character echo: `speak_character()` to first sound | 62 ms (65), n=30 | 71 ms (98), n=30 | 69 ms (75), n=30 |
| `stop()` during a sentence, to silence | 14 ms (15), n=24 | 8 ms (10), n=30 | 9 ms (10), n=30 |
| `stop()` + key echo during a sentence, to the key's sound | 46 ms (79), n=15 | 47 ms (84), n=30 | 41 ms (78), n=30 |

All runs used libspiel 1.0.4 and speech-provider-espeak built from source, in Orca's CI
container (openSUSE Tumbleweed), on PipeWire with a null sink. Latency is from the Orca
API call to the first 2.5 ms block above the noise floor at the sink's monitor.
Distributions are wide (p90 in brackets) because the audio stream start dominates.

Cancellation on a key press is immediate with Spiel: `stop()` reaches silence in ~9 ms,
faster than Speech Dispatcher. Key echo is about 16 ms slower than Speech Dispatcher at
the median. That gap is in libspiel, not in Orca: the provider and libspiel produce the
first audio buffer in ~8 ms (measured with a `fakesink`), but libspiel sets its pipeline
to `NULL` after every utterance, so every key echo re-opens the audio stream. In an
8-trial experiment with libspiel 1.0.1, keeping the pipeline in `READY` instead cut the
median key echo from ~91 ms to ~54 ms. See "What Spiel needs". Orca's own share of each
key echo went from up to ~7 ms (two voice lookups) to microseconds.

---

## Per-commit rationale

References to Speech Dispatcher's backend are to `src/orca/speechdispatcherfactory.py` at
`074b00109`. References to Speech Dispatcher itself are to speech-dispatcher 0.12.

### 1. `bb159a364` build: Don't build libspeechprovider's docs and tests for Spiel

- **Problem:** `meson setup --force-fallback-for=spiel -Dspiel=true` fails with
  "Program 'gi-docgen' not found", because Spiel's own libspeechprovider subproject
  defaults to building its documentation.
- **Change:** `libspeechprovider:docs=false` and `libspeechprovider:tests=false` in
  `project()` default options. Setting them in the dependency's `default_options` works
  with Meson 1.12 but is ignored by Meson 1.0 (Orca's minimum); both were tested.
- **Matches:** not a speechd behaviour; it makes the documented Spiel build work.

### 2. `864f242ac` build: Require Spiel 1.0.2, and use 1.0.4 as the fallback

- **Problem:** Spiel 1.0.1 (the wrap's revision) calls the provider's `Synthesize()` with
  an empty language (`// XXX: Send utterance language`). Fixed upstream in 3217826, first
  released in 1.0.2.
- **Change:** minimum `spiel-1.0 >= 1.0.2`; wrap revision `SPIEL_1_0_4`.
- **Matches:** prerequisite for commit 3.

### 3. `10e120df4` Spiel: Tell the provider which language to speak

- **Problem:** `Spiel.Utterance.language` was never set. eSpeak's provider then uses its
  default language, so French text, including automatic language switching, was read
  with English rules.
- **Change:** set the language from the ACSS family, choosing among the voice's own
  languages: exact language-dialect, then the language, then any dialect.
- **Matches:** `_set_family()` (line 248), which calls `set_language(lang)` and then
  `set_language(lang-dialect)` for every utterance.

### 4. `201f2d566` Spiel: Report Say All progress from word, sentence, and range events

- **Problem:** the range/word/sentence callbacks had `TODO: map start/end to
  current_offset/current_end_offset`; the word callback set the offsets without the
  utterance's start offset; the mark callback ignored the mark's name. Say All could not
  leave the caret on the last word spoken.
- **Change:** a small builder converts text to SSML and records the source offset of every
  character it emits, so the provider's offsets (which include markup; verified with
  eSpeak) map back to the plain text. Progress is reported relative to the utterance's
  start; the position is reset when an utterance starts and set to the end before
  completion; marks named `start:end` are parsed. The finest events available are used:
  marks, then words, ranges, sentences.
- **Matches:** the index-mark callback in `_say_all()` (line 361): `current_offset =
  start_offset + start`, `current_end_offset = start_offset + end`; `BEGIN` resets to
  `start_offset`; `END` sets `current_offset = end_offset` before `COMPLETED`.

### 5. `5d06367df` Spiel: Apply the pitch range (inflection)

- **Problem:** `ACSS.PITCH_RANGE` (voice settings, the increase/decrease inflection
  commands) was ignored; the Speech Provider interface only has pitch and rate.
- **Change:** for voices with `SSML_PROSODY`, wrap the text in
  `<prosody range="{20 * r - 100:+d}%">`; nothing is added at the default (5.0).
- **Matches:** `_set_pitch_range()` (line 236), which sends `20 * r - 100` (-100..100).
  eSpeak's SSML gives `range = base * (100 + N) / 100` with base 50, i.e. `10 * r`, which
  is exactly the `espeakRANGE` Speech Dispatcher's eSpeak module computes from the same
  value (`espeak_set_pitch_range()` in `src/modules/espeak.c`).

### 6. `8b27cefb1` Spiel: Present punctuation according to the punctuation level

- **Problem:** the level and the per-utterance "all" override for code
  (`ACSS.PUNCTUATIONS`) were ignored.
- **What Speech Dispatcher does:** the backend only calls `set_punctuation()` (`_set_punctuation()`,
  line 199, and `_apply_acss()`). The work is done by the *server's* symbol
  pre-processing (`insert_symbols()` in `src/server/symbols.c`, `SymbolsPreproc "char"`,
  NVDA's `symbols.dic`), before the module sees the text. Its output for a test corpus at
  each level was captured from speechd's debug log; e.g. "user@example.com (or not)."
  becomes "user example com (or not)." at None, "user at example dot com ..." at Some,
  adds "left paren" and "right paren" at Most, and "dot" for the sentence end at All.
- **Decision:** verbalise in Orca, with names from the voice via SSML `say-as`. SSML alone
  has no notion of a punctuation level, and Spiel has no setting for one, so the level
  logic has to be on Orca's side, as it is on speechd's. But the *names* come from the
  synthesizer with `<say-as interpret-as="characters">`, so they are in the voice's
  language and Orca does not reintroduce translated symbol tables (removed in
  e006999e0, for #313). The table holds only each symbol's level and whether it is kept
  for prosody, from `symbols.dic`, plus its context rules (sentence and phrase
  endings, decimal points, negative numbers, in-word apostrophes, ellipses). Symbols
  below their level become spaces, so offsets are unchanged and no SSML is needed
  unless something is named. With eSpeak, the result has the same shape as speechd's at
  every level. The names differ in wording ("at sign" vs "at", "exclamation mark" vs
  "bang"); eSpeak even says "tick" for an in-word apostrophe, as speechd does. Voices
  without `say-as` get the removals only.
- **Matches:** speechd's symbol levels and preservation; `test_speechdispatcherfactory.py`'s
  override-scoping tests have Spiel equivalents.

### 7. `cbd7172cf` Spiel: Support the capitalization styles

- **Problem:** `update_capitalization_style()` did nothing.
- **Change:** none: lowercase the character; spell: `capital %s` (new translatable string)
  around the letter's `say-as`; icon: a 30 ms tone through Orca's sound player before the
  letter, also for single capitals given to `speak()`/`speak_key_event()`. Also escape
  the character given to `say-as`.
- **Matches:** `speak_character()` (line 460) lowercases for none and sets
  `set_cap_let_recogn("spell")` only around `char()` (line 483); `update_capitalization_style()`
  (line 168) sets icon globally, which with eSpeak is `espeakCAPITALS=1`, a sound before
  capitals. Limitation: Orca cannot put the icon inside words in a provider's audio.

### 8. `4ea529bd0` Spiel: Identify synthesizers by provider id, and list them

- **Problem:** `get_speech_servers()`/`set_output_module()` use the provider's D-Bus name,
  but `get_output_module()` returned its display name, and `list_output_modules()` was
  the base class's `()`. So the current synthesizer never matched the list: Preferences
  always selected the first one, the `CurrentSynthesizer` D-Bus setter always reported
  failure, and `cycle_synthesizer` said "Cannot get output modules". Also, creating a
  provider's server before the default one fell back to the default.
- **Change:** return and list provider ids; create the shared speaker before checking ids.
- **Matches:** `get_output_module()` (line 636) and `list_output_modules()` (line 748)
  both use module names, the same ids as the synthesizer list.

### 9. `1b2567e26` Spiel: Implement the speech server health check

- **Problem:** `is_responsive()` always returned True, so a wedged provider hung Orca
  instead of being noticed by the speech manager.
- **Change:** `org.freedesktop.DBus.Peer.Ping` to the provider, bounded by the timeout.
  Verified with the real eSpeak provider: 1.7 ms when healthy; True after it is killed
  (D-Bus activation restarts it); False after 0.5 s when it is stopped (SIGSTOP).
- **Matches:** `is_responsive()` (line 644), a probe round trip bounded by the timeout.

### 10. `b0675be48` Show synthesizer names rather than their ids

- **Problem:** Preferences listed, and the cycle command spoke, Spiel's D-Bus names
  ("org.espeak.Speech.Provider").
- **Change:** `SpeechServer.get_output_module_name()`; the synthesizer combo keeps the id in
  a second column and shows the name; the cycle command presents the name. For Speech
  Dispatcher, names equal ids, so nothing changes.
- **Matches:** Speech Dispatcher shows its module names, which are already human-readable.

### 11. `18844445d` Spiel: Choose voices by language, then name, and do it quickly

- **Problem:** with eSpeak's ~200 voices × ~150 languages, voice lookup scanned every
  pair: 3.3 ms per lookup for the default voice name, twice per key echo. Building the
  profiles concatenated tuples: 0.7 s at startup and on every provider switch. A family
  without a name got the first voice whatever the language. A voice set via D-Bus
  overrode every later utterance's family, defeating voice types and language switching.
- **Change:** an index by name and language, rebuilt when voices change (lookup
  0.005 ms; update 17 ms); language first, then name; the D-Bus voice no longer overrides
  per-utterance families (the speech manager already updates the default family);
  `get_voice_family()` reports the voice and language last used.
- **Matches:** `_set_family()` (line 248) sets language, then synthesis voice, for every
  utterance from its family; `get_voice_family()` reports the last synthesis voice and
  language.

### 12. `c3528f6cc` Integration Tests: Test the Spiel backend with a Speech Provider

- **Problem:** the integration tests use the no-audio test server, so no real backend is
  exercised, and the only backend tests were Speech Dispatcher's unit tests.
- **Change:** a `spiel` suite running the backend through libspiel against a mock provider
  on a private bus. It runs in-process and is skipped without Spiel.
- **Matches:** extends coverage to the Spiel backend where feasible. The rest of the
  integration suites test presentation, not the backend, so running them against Spiel
  would add time without testing anything more of it.

---

## What Spiel needs for full parity

These are outside Orca. None of them is required for this series to be useful.

1. **libspiel: SSML mark names are lost** (all releases through 1.0.4 and `main`).
   `spiel-provider-src.c` posts each mark event's name under the key `mark_name`, but
   `spiel-speaker.c` (`_process_going_to_speak_message`) reads it from `name`, so
   `mark-reached` is always emitted with a NULL name and a runtime-check warning. Orca's
   Say All copes, but cannot use marks for progress until this is fixed. One-line fix:
   read `"mark_name"` in `spiel-speaker.c`.
2. **libspiel: re-opening the audio sink for every utterance.**
   `_advance_to_next_entry_or_finish()` sets the whole pipeline to `GST_STATE_NULL`, so
   the next utterance creates a new PulseAudio/PipeWire stream. This is most of Spiel's
   extra key-echo latency. Keeping the sink prepared between utterances (`READY` at
   least; ideally `PAUSED`/`PLAYING` with the per-utterance source elements flushed)
   would close most of the gap with Speech Dispatcher. The removed source elements also
   need to be set to `NULL` before they are disposed.
3. **libspiel: Spiel 1.0.1 drops the utterance language.** Fixed in 1.0.2; distributions
   should ship at least that (this series requires it).
4. **Speech Provider interface: no punctuation or capitalization settings.** This series
   does in Orca what Speech Dispatcher does in its server (symbol pre-processing), and
   gets symbol names through SSML. A `punctuation` and `capital letters` hint in
   `Synthesize()` (or as voice features) would let providers that have their own
   handling, such as eSpeak's `espeakPUNCTUATION` and `espeakCAPITALS`, do it natively,
   including the capitals sound inside words, which Orca cannot add to a provider's
   audio. The same goes for the pitch range, which only works through SSML prosody.
5. **speech-provider-espeak: SSML marks are not forwarded.** eSpeak emits
   `espeakEVENT_MARK`, but `synth_callback` forwards only word and sentence events and
   the voices don't advertise `EVENTS_SSML_MARK`. Speech Dispatcher's eSpeak module uses
   marks for Say All; forwarding them (with item 1 fixed) would let Orca use its own
   word numbering, which is robust against providers that report offsets differently.
6. **speech-provider-espeak: MBROLA voices are listed without MBROLA.** 94 of the 198
   voices are `mb/*` voices, listed even when MBROLA isn't installed and listed for all
   ~150 languages rather than their own. Without MBROLA they cannot be used. They
   should be listed only if the MBROLA voice data exists, and with their own language.
7. **speech-provider-espeak: a full stop spoken by name is read twice.** With
   `<say-as interpret-as="characters">.</say-as>.`, eSpeak says "dot dot". Orca avoids
   it by not keeping the full stop after its name, so this is cosmetic.
