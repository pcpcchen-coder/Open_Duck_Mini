> [繁體中文](speech-level-proposal.md) | [English](speech-level-proposal.en.md)

# Proposal: sending the volume of Nous's speech to the duck (`speech_level`)

Status: **implemented** (2026-11-29). After the user agreed, it was implemented and merged as pcpcchen-coder/AIOS#159 (DUCK-3), and on the same day it was confirmed on the real hardware that the duck's head nods along while Nous speaks ([validation record](../../docs/validation/duck-speech-level-2026-11-29.md)). Below is the proposal written before the implementation; differences from the implementation: the field is named `rms` (not `level`); the measurement hooks into where the page plays the remote stream, so both realtime voice routes have it; the full-scale value 0.2 is still not calibrated (the `speech_level` values seen on the real hardware were mostly 0.05–0.25, so the nod range was not fully used).

## 1. Why do it

The duck's "nodding along with the volume while speaking" needs `speech_level` in duck-link `presence` (0–1; the schema already has this field, so the protocol does not need to change). duckd has not received it even once since boot (`duckd-ctl status` read on 2026-11-29: `speech_level_seen` is 0), and the settings page truthfully shows 「沒收到說話音量」 ("No speaking volume received") (ADR-0014 addendum §C).

In ADR-0014 addendum §D, line A recommended that AIOS carry `speech_level` while `speaking`, because that is the sound actually played; the other option (line D estimating the duck's own voice from the microphone) needs a new perception message, and the protocol would need a proposal first. This proposal follows line A's recommendation.

§6 of `aios-integration-plan.md` originally recommended "compute it on the duck", on the premise that "the sound is played through the duck's audio layer". Route 2's sound is played by Chromium on the Pi directly to ALSA and does not go through the duck's audio layer, so this is changed to measuring it in the page.

## 2. What already exists (AIOS main `607db1d`, checked read-only)

| What | Where | Notes |
|---|---|---|
| The page measures the volume of Nous's reply | `browserWatchLevel` in `src/live-voice.ts` | AnalyserNode RMS on the remote (model) audio stream, one number every 50 ms; currently used only to judge "replying" (threshold `SPEAKING_RMS = 0.02`) |
| The core turns the volume into `speech_level` | `{ kind: "speech_level"; rms }` in `server/duck/presence.ts` | Accepted only while `speaking`; `rms / 0.2` clamped to 0–1, rounded to 0.05; sent only at least 200 ms apart and with a change of at least 0.1 |
| Sending to the duck | `sendDuckPresence(link, state, speechLevel)` in `server/duck/exec.ts` | Already carries `speech_level` |
| The route for the page to report voice state | `POST /api/realtime/phase` (DUCK-2) | Only the duck terminal's page, and only the call's owner, can send |

**Only one piece is missing: the volume the page measures is not sent to the core.**

## 3. Recommended approach

1. **Page** (only the duck terminal's page, `settings.duck.terminal`): while the call is `speaking`, take the RMS that `browserWatchLevel` is already measuring every 100 ms (about 10 Hz), and send it only when it differs from the last one sent by more than a small threshold. Stop when `speaking` ends. No new measurement is added, and the microphone is not touched.
2. **Transport**: extend the existing `POST /api/realtime/phase` so that it can also carry `level` while `speaking` (a number; reject anything outside 0–1); or open a separate `POST /api/realtime/level`. The former is recommended, since validation and permissions (session ticket, call owner, duck terminal only) are all reused.
3. **Core**: on receipt, hand a `{ kind: "speech_level", rms }` to the existing presence driver. Throttling follows the driver's current rules; to get close to 10 Hz, change `levelIntervalMs` from 200 to 100.
4. **Flag**: follows `NOUS_DUCK` (off by default); when it is off the route does not accept `level`, and behavior is unchanged.
5. **Full-scale value**: `fullScaleRms = 0.2` has not been calibrated. The first version keeps it; later, measure the RMS distribution of a stretch of real replies on the real hardware and adjust.

## 4. Privacy

- The only thing sent is one number, "how loud Nous's own voice is", measured on the stream of the model's reply, **not the microphone**.
- Not saved to a file, not put into a trace; the core does not log each value (it only adds them up in counters).
- The duck side uses it only to decide how far to nod.

## 5. Volume

- Page → core: about 10 small POSTs per second while speaking, over the SSH tunnel (Pi → Mac).
- Core → duck: at most 5–10 `presence` messages per second (throttled by the driver). duckd already receives `presence`.

## 6. Tests (at implementation time)

- AIOS fixture tests: accepted only while `speaking`; other pages or non-owners get 403; not accepted when the flag is off; values outside 0–1 rejected; the driver's throttling and rounding.
- Real hardware: say something, and check that `speech_level_seen` in `duckd-ctl status` increases and the head nods along with the volume; measure the load on the Pi and the Mac once.

## 7. Not decided

- Whether to extend `/api/realtime/phase` or open a separate route (the former is recommended).
- Whether to do only the ChatGPT plan path, or the API key path too (both have a remote stream; for the first version it is recommended that both be wired to the same measurement).
- Whether to make the full-scale value a setting.
