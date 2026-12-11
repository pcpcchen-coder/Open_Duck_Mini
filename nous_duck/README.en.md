> [繁體中文](README.md) | [English](README.en.md)

# Nous Duck

Build a full-size (100%) [Open Duck Mini v2](../README.md) and connect it to [Nous (AIOS)](https://github.com/pcpcchen-coder/AIOS): **Nous is the brain, the duck is the body.**

This directory holds all of this fork's own development. Upstream files are never modified (see the root [`CLAUDE.md`](../CLAUDE.md), Traditional Chinese only).

## Current status (2026-11-29)

| Item | Status |
|---|---|
| Printing | All 51 original parts printed ([progress](docs/build_log/print_status.md)) |
| Procurement | Sourcing hardware ([checklist and suppliers](docs/build_log/README.md)) |
| Assembly | The body is assembled far enough to stand on the floor by itself (14 servos, Pi 4, BNO055, foot switches, the microphone array on top of the head, a USB speaker); the two eye displays are wired to the Pi but not yet mounted in the head; no camera and no charging dock yet |
| Software | The first version of the assembly viewer is usable ([download the HTML](assembly_viewer/release/duck_viewer.html)): a single HTML file that opens offline and shows 138 parts, the 14 servo IDs, and the 15 assembly steps from the upstream CAD, with exploded and X-ray views ([pipeline record](docs/validation/viewer-pipeline-2026-11-13.md), [front-end record](docs/validation/viewer-web-2026-11-15.md), Traditional Chinese only; validated by unit tests and a headless browser). The head controller for V3 "look at the person who is talking" is done and passes unit tests and a MuJoCo simulation ([record](docs/validation/look-at-sim-2026-11-16.md), Traditional Chinese only; not on hardware). The BOM and all other modules are still "Planned" |
| Design | Mobile-companion requirement [R-001](docs/requirements/R-001-mobile-companion.md) (navigation, mobile conversation, wake-and-find, auto-docking) and ADR-0002 to 0006 (including switchable privacy settings) are drafts or partly accepted; the "follow me / wait here" requirement [R-002](docs/requirements/R-002-follow-me.md) and [ADR-0007](docs/adr/ADR-0007-follow-me-and-wait-here.md) are drafts (design only; implementation comes later); the duck's voice (Nous's voice with a voice changer) is in [ADR-0010](docs/adr/ADR-0010-duck-voice.md) (design only, Traditional Chinese only); the memory system [ADR-0011](docs/adr/ADR-0011-duck-memory.md) is accepted (reuses the Nous memory layer, and you can say "remember" next to the duck; design only, Traditional Chinese only); the low-battery return-home interaction requirement [R-003](docs/requirements/R-003-low-battery-return.md) and [ADR-0012](docs/adr/ADR-0012-low-battery-return-interaction.md) are partly accepted (return home quietly at night, return home even when the link is down, estimate charge from voltage only; design and nominal estimates only, Traditional Chinese only); [ADR-0018](docs/adr/ADR-0018-docked-interaction.md) (still talking and interacting while charging: head motion and eye expressions on the dock; Traditional Chinese only) is a draft; phases are in the [roadmap](docs/roadmap.md) (Traditional Chinese only) |
| Hardware validation | Yes (2026-11-26 to 29): saying "Hey 鴨子" starts a conversation through the duck's own speaker, the head engages by itself during a conversation and turns towards the speaker, the two eye displays follow the conversation state, and crouching and standing up in place (on the floor, unsupported). **It cannot walk yet**; every item has only a few runs, and the level and limits of each are in the [status overview (2026-11-29, Traditional Chinese only)](docs/companion/status-2026-11-29.md) |

## Division of work

- **Nous (Mac mini)**: voice, vision, memory, decisions.
- **Duck (for now a single Pi 4 on trial, with gait plus safety and perception as separate services; if that falls short, split back into a Pi Zero 2 W plus a Pi 4, see [ADR-0008](docs/adr/ADR-0008-single-board-pi4.md), Traditional Chinese only)**: gait, motion, safety (safety decisions happen only on the duck). After R-001 it also adds indoor localization and navigation, audio capture and playback, a wake word, finding people, and automatic docking.
- The two sides communicate only through the versioned JSON Schemas in [`protocol/`](protocol/README.en.md).

See the [architecture](docs/architecture.md) and [ADR-0001](docs/adr/ADR-0001-duck-role-in-nous.md) (both Traditional Chinese only).

**Update 2026-11-26**: for implementation progress on the companion features (conversation, eyes, walking, vision-linked motion, navigation, docking) see [`docs/companion/steps.md`](docs/companion/steps.md), and for the design see [`docs/companion/README.md`](docs/companion/README.md) (both Traditional Chinese).

**Update 2026-11-29**: what has run on the real duck since 2026-11-26, and what is still not done, is collected in [`docs/companion/status-2026-11-29.md`](docs/companion/status-2026-11-29.md) (Traditional Chinese only). The "Software" and "Design" rows above and the status column of the directory table below stop at 2026-11-26; where they disagree with the current state, that page is authoritative.

**Update 2026-12-10**: the development history is collected in an interactive page, [`docs/devlog/index.html`](docs/devlog/index.html) (download it and open it in a browser): which PRs were merged each day, the validation records, the ADRs, the daily observations, and a 16-step path for students to rebuild the duck in order. See [`docs/devlog/README.md`](docs/devlog/README.md) (Traditional Chinese only).

## Directories

| Path | Contents | Status |
|---|---|---|
| [`docs/handoff/`](docs/handoff/README.md) | Handoff summary, environment survey, ChatGPT conversation log, upstream BOM | Done |
| [`docs/requirements/`](docs/requirements/README.md) | Requirement records | R-001, R-002, R-003 |
| [`docs/architecture.md`](docs/architecture.md) | Division of work and data flow between the duck and Nous | Draft |
| [`docs/roadmap.md`](docs/roadmap.md) | Phases and gates, decisions waiting for the owner | Draft |
| [`docs/stereo_vision_plan.md`](docs/stereo_vision_plan.md) | Stereo vision plan: what the duck can do with the AR0144 camera, limits, and order of work (Traditional Chinese only) | Planned (draft) |
| [`docs/adr/`](docs/adr/README.md) | Architecture decision records | ADR-0001 to 0013, 0018 |
| [`docs/build_log/`](docs/build_log/README.md) | Printing, procurement, assembly, and calibration progress | Printing complete, procurement underway |
| [`docs/validation/`](docs/validation/README.md) | Hardware and test records | 10 records (3 include hardware runs on the Pi 4 and servos; the duck is not assembled or walking yet) |
| [`assembly_viewer/`](assembly_viewer/README.md) | ① Offline single-HTML 3D assembly viewer (first deliverable) | First version usable (pipeline, steps, front end); BOM planned |
| [`protocol/`](protocol/README.en.md) | ② duck-link protocol (JSON Schema) | v0 draft usable (schema, examples, tests) |
| [`robot/`](robot/README.md) | ③ On-board software (single Pi 4 on trial, Python) | [`duckd/`](robot/duckd/README.md) (unit tests, tunnel end-to-end with a simulated body; real head untested), [`navigation/`](robot/navigation/README.md) (simulation), [`perception/`](robot/perception/README.md) and [`audio/`](robot/audio/README.md) (synthetic data, measurements on the Pi), `eyes/` (preview images), [`servo_console/`](robot/servo_console/README.md) (real hardware) |
| [`nous_adapter/`](nous_adapter/README.en.md) | ④ `app.duck.*` adapter and terminal to move into AIOS (TypeScript) | Hub, 17 tools, and `duckctl` usable (against the mock and duckd with a simulated body); not yet in AIOS |
| [`sim/`](sim/README.md) | ⑤ MuJoCo simulation | `walk_sim/` (whole-body walking), `nav_sim/` (navigation and docking), `look_at_sim/` usable; none compared against the real robot |
| [`hardware/`](hardware/README.md) | ⑥ Modifications: MG995 head prototype, expression modules, wiring, sensor head, perception board, charging dock | Planned; the [charging dock](hardware/dock/README.md) is design v0 (STL files generated; not printed, not tested on hardware; docs in Traditional Chinese) |
| [`tools/`](tools/README.md) | Development tools (upstream-untouched check, ChatGPT share-page converter, ChatGPT viewer comparison) | Usable |

Documents other than this README and the `protocol/` and `nous_adapter/` READMEs are in Traditional Chinese only.

## Main hardware

- Feetech STS3215-C001 (7.4 V, 1:345) × 14. IDs: right leg 10–14, left leg 20–24, neck and head 30–33.
- Raspberry Pi Zero 2 W, Waveshare Bus Servo Adapter, BNO055 IMU, 2S 18650 battery (per the [upstream BOM](docs/handoff/upstream_bom.csv)).
- The five MG995 servos on hand are used only for a head prototype.
- R-001 additions (planned): a Raspberry Pi 4 perception board, a Waveshare AR0144 stereo camera, a standard reSpeaker XVF3800 USB 4-Mic Array (the same model FamilyRecorder uses; camera and microphone array both on the head), a physical privacy switch, two 1.28-inch round displays as eyes, rear charging contacts, and a charging dock.

## Dependencies

The on-board runtime uses [apirrone/Open_Duck_Mini_Runtime](https://github.com/apirrone/Open_Duck_Mini_Runtime) (`v2`), installed with pip from git at a pinned commit. It is not forked for now.

## Syncing with upstream

```bash
git remote add upstream https://github.com/apirrone/Open_Duck_Mini.git   # first time only
git fetch upstream
git merge upstream/v2
bash nous_duck/tools/check_upstream_untouched.sh upstream/v2
```
