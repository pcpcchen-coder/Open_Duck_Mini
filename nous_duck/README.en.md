> [繁體中文](README.md) | [English](README.en.md)

# Nous Duck

This is a full-size (100%) [Open Duck Mini v2](../README.md) with voice conversation, expressive eyes, and a tracked base, connected to [Nous (AIOS)](https://github.com/pcpcchen-coder/AIOS): **Nous is the brain, the duck is the body.**

This repo is a fork of [apirrone/Open_Duck_Mini](https://github.com/apirrone/Open_Duck_Mini). All of our own work lives in `nous_duck/`, and upstream files are never modified (rules in the root [`CLAUDE.md`](../CLAUDE.md)). If you only want to build the original duck, the [upstream README](../README.md) is all you need.

Most documents linked from this page are in **Traditional Chinese only**. The exceptions are this README and the documents under [`protocol/`](protocol/README.en.md) and [`nous_adapter/`](nous_adapter/README.en.md) that have an `.en.md` version.

<img src="hardware/tracks/images/legless_with_duck.png" alt="The duck's upper body on the legless tracked base (CAD render)" width="560">

*CAD render of the legless tracked base, not a photo. The translucent part is the original upstream upper body.*

## What this fork adds to the original

**What the validation levels mean**

| Level | Meaning |
|---|---|
| Real robot | Ran on the actual duck (or its Pi 4), with a record you can read. Most items have only a few runs, so this does not mean reliable |
| Simulation | Ran only in MuJoCo or in our own simulators |
| Unit tests | Software tests only, in some cases plus a headless-browser check of the page |
| Design | Drawings or CAD exist; nothing has been built yet |

### Moving around

| Item | Where it stands | Validation level |
|---|---|---|
| **Tracked base (legless version)** | Both legs come off and the upper body sits on two TPU tracks, driven by two of the original STS3215 leg servos. This has been the main way to move since 2026-12-11. The tracks slip when turning in place, so heading uses gyro feedback from the BNO055. Top speed is about 0.12 m/s, and there is **no collision avoidance**. [Docs](hardware/tracks/README.md), [ADR-0026](docs/adr/ADR-0026-tracks-legless-main-locomotion.md), [ADR-0027](docs/adr/ADR-0027-tracks-heading-feedback.md) | **Real robot**: two full turns in place each way, back to the starting heading by eye (experimental script, once each); one 90° left turn with the main on-board program; three 3 m straight runs. Automatic stops on tilt and low voltage have unit tests only |
| Short moves by voice | For example "go forward 10 centimetres" (in Chinese); calling "鴨子，停" ("duck, stop") on the way stops it. [ADR-0034](docs/adr/ADR-0034-voice-control-head-and-tracks.md) | **Real robot**: 5 forward moves and 1 right turn ([record](docs/validation/voice-move-first-2026-12-25.md)). Reversing and turning left have not been tried |
| Home navigation | Plans a route on a map made in advance. [Docs](robot/navigation/README.md), [ADR-0028](docs/adr/ADR-0028-home-nav-tracks-stage1.md) | **Real robot for straight lines only**: synthetic map, wooden floor, three runs to a 3 m goal, about 2.9 m actually travelled ([record](docs/validation/nav-firstrun-line-2026-12-20.md)). Turns, carpet, and real rooms are simulation only |
| Tap the map to go | Tap a spot on the map in the console and the duck sets off. [ADR-0030](docs/adr/ADR-0030-tap-to-go-console.md) | Unit tests, headless browser |
| Obstacle detection ahead | Uses the stereo camera to check whether something is in the way. [ADR-0029](docs/adr/ADR-0029-front-obstacle-stop.md) | Unit tests (synthetic images). The real camera has not been stereo-calibrated |
| Walking on two legs | A side track, currently stopped. Crouching and standing up in place work; it falls when walking forward or turning right, and we have not found the cause. [Crouch and stand](docs/validation/duckd-posture-2026-11-28.md), [last walking trials](docs/validation/walk-turnR-2026-12-09-11.md) | **Real robot, walking did not succeed** |

### Conversation, eyes, and head

| Item | Where it stands | Validation level |
|---|---|---|
| **Round-display eyes** | Two 1.28-inch GC9A01 displays with 25 expressions drawn in code. They follow the conversation state and blink on their own, and the outer ring turns cyan while the camera is on. [Docs](robot/eyes/README.md), [hardware](hardware/expression_mods/gc9a01_eyes.md) | **Real robot**: checked by eye ([display](docs/validation/eyes-render-speed-2026-11-27.md), [ring](docs/validation/eyes-ring-2026-11-29.md), [blinking](docs/validation/auto-blink-on-duck-2026-12-27.md)). Changing the eyes to match the mood of the speech, and expression sounds, have unit tests only |
| **Voice conversation and wake word** | Say "Hey 鴨子" ("Hey duck", pronounced *yāzi*) to start talking; the voice comes from the duck's own speaker. The wake word is recognised on the Pi. The conversation itself needs Nous on a Mac and a cloud voice model. [Docs](robot/audio/README.md) | **Real robot**: [first conversation](docs/validation/duck-first-voice-call-2026-11-27.md). The wake word worked 24 times out of 40, and clearly worse with a TV on ([record](docs/validation/wake-word-live-2026-12-26.md), one speaker only) |
| Turning the head towards a voice | During a conversation the head turns towards the person speaking, using the direction from the microphone array | **Real robot**: within ±45°, 22 of 22 correct on the right and 5 of 8 on the left ([record](docs/validation/duckd-voice-follow-2026-11-29.md)) |
| Seeing faces | Detects the direction of a face on the Pi. [Docs](robot/perception/README.md) | Direction: **real robot**, but the detection rate was not measured properly ([record](docs/validation/camera-ar0144-2026-11-29.md)). Head following a face: simulation ([record](docs/validation/look-at-sim-2026-11-16.md)); decided on 11-29 not to pursue it for now. Reporting whether a face is visible: unit tests ([record](docs/validation/camera-service-synthetic-2026-12-24.md)); switched off until the camera has been measured on the real robot |
| Asking about a single photo | Takes one photo when you ask for it in a conversation and lets a cloud model look at it. [ADR-0039](docs/adr/ADR-0039-look-and-tell-photo.md) | **Real robot, not reliable yet**: 3 of 3 photos were taken and delivered, but the model answered for only 1; the other 2 timed out ([record](docs/validation/photo-on-duck-2026-12-26.md)) |

### Charging, controls, and the Nous side

| Item | Where it stands | Validation level |
|---|---|---|
| **Charging dock** | Shaped like an armchair, charging through contacts on the duck's back. It is printed and in use. It currently passes 5 V straight through; the detect-before-power circuit in the design has not been built. [Docs](hardware/dock/README.md) | **Real robot**: the duck can answer whether it is charging (judged from the power drawn at the dock's wall plug, [record](docs/validation/voice-look-and-dock-plug-2026-12-25.md)); the camera recognises the tags on the dock ([record](docs/validation/dock-tag-onsite-2026-12-25.md)) |
| Automatic docking | Backing into the dock by itself. [ADR-0004](docs/adr/ADR-0004-docking-and-charging.md), [ADR-0037](docs/adr/ADR-0037-tag-localization-stop-and-look-up.md) | Simulation: 32 of 40 round trips ended docked ([record](docs/validation/dock-paper-tags-sim-2026-12-25.md)). **The real duck has never docked by itself** |
| **Settings page and console** | Change settings, read voltage and temperature, and move the head and tracks from a phone or computer browser. [Settings page](robot/settings/README.md), [console](robot/servo_console/README.md) | **Real robot**: connecting, small head movements, voltage and charging history ([11-25](docs/validation/servo-console-2026-11-25.md), [12-26](docs/validation/console-update-2026-12-26.md)); the "Tracks" tab was tried on 12-19 with the tracks off the ground ([record](hardware/tracks/bench-test.md)). For the version installed on 12-26, there is no record of using the joystick, the expression buttons, or the "Home" tab on the real robot |
| **3D assembly viewer** | One HTML file that works offline: 138 parts, 14 servo IDs, 15 assembly steps. [Docs](assembly_viewer/README.md) | Unit tests, headless browser ([record](docs/validation/viewer-web-2026-11-15.md)). Nobody has built a duck by following the steps yet |
| Tools on the Nous side | 19 `app.duck.*` tools that talk to the duck over the [duck-link protocol](protocol/README.en.md). [Docs](nous_adapter/README.en.md) | Integration tests (against a simulated duck); used on the **real robot**: conversation, turning the head, changing expression, short moves, asking about charging, taking a photo |
| Memory | Say "記住…" (remember…) to the duck, then "確認記住" (confirm remember). Uses the Nous memory code with a separate store on the Mac; nothing is stored on the duck. [ADR-0011](docs/adr/ADR-0011-duck-memory.md) | The code is in AIOS; **real robot** 2027-01-01: the user said it remembered, 2 facts in total ([record, in Chinese](docs/validation/duck-memory-live-2027-01-01.md)) |

### Hardware designs

| Item | Where it stands | Validation level |
|---|---|---|
| [New head shell](hardware/head_shell/README.md), [neck ribs](hardware/neck_ribs/README.md) | The head shell has room for both eye displays, the stereo camera, the microphone array, and the speaker | **Real robot**: printed and fitted ([record](docs/validation/newhead-check-2026-12-04.md)) |
| [Box shell](hardware/box_shell/README.md), [dome shell](hardware/dome_shell/README.md) | Swappable covers that go over the outside and share the same mounting points | Design, not printed |
| [Servo board case](hardware/board_cases/README.md), [duck light mount](hardware/duck_light/README.md), [webbed feet](hardware/duck_feet/README.md) | A circuit board case, a mount for a small light at the front of the base, and webs that fit over the original feet | Design, not printed |

## Pictures

| The 25 eye expressions (drawn in code) | Assembly viewer |
|---|---|
| <img src="docs/validation/media/eyes-expressions-2026-11-18.png" alt="Preview of the 25 eye expressions" width="400"> | <img src="docs/validation/media/viewer-web-2026-11-15-step4-ui.png" alt="Screenshot of the 3D assembly viewer" width="400"> |

| Track control page in the console (**simulated** servos) | Charging dock (CAD render) |
|---|---|
| <img src="docs/validation/media/console-tracks-2026-12-11-driving.png" alt="Track control page in the console, simulated data" width="400"> | <img src="hardware/dock/images/dock_docked_front.png" alt="Render of the duck in the charging dock" width="400"> |

| Box shell (design, not printed) | Dome shell (design, not printed) |
|---|---|
| <img src="hardware/box_shell/images/three_views.png" alt="Three views of the box shell" width="400"> | <img src="hardware/dome_shell/images/three_views.png" alt="Three views of the dome shell" width="400"> |

- The console screenshot is from 2026-12-11. The text in it saying the base is not printed and not tested describes that date.
- The dock picture shows the first design, with a duck on legs and a single tag. The duck now sits on tracks, and there are two 75 mm tags.

## Things you can use directly

Most interfaces and documents are in **Traditional Chinese only**. The table says what each item needs and which of our own settings it is tied to.

| Item | What you need | Limits |
|---|---|---|
| **3D assembly viewer**<br>[`duck_viewer.html`](assembly_viewer/release/duck_viewer.html) (about 4.3 MB) | Just a browser: Chrome 80, Firefox 113, Safari 16.4, or later. On the file page, choose "Download raw file", save it, then open it | Built from the upstream v2 CAD, so it works for the original duck. Chinese interface only. The CAD has no wires, screws, or foot switches |
| **Servo console**<br>[`robot/servo_console/`](robot/servo_console/README.md) | Raspberry Pi 4, STS3215 servos, a USB servo board, a BNO055. Without hardware you can [try it on a computer with simulated data](robot/servo_console/README.md#在電腦上試模擬匯流排不碰硬體) | Chinese interface only; the deploy script is tied to our host name and folders. **No password by default**, so anyone on the same network can move the servos. Not tried on a Pi Zero 2 W |
| **Tracked base print files**<br>[`hardware/tracks/stl/`](hardware/tracks/stl/), [print guide](hardware/tracks/printing.md) | A 256 mm printer, about 810 g of PLA and 140 g of TPU 95A (estimates), and two of the removed STS3215 leg servos switched to wheel mode | Both legs have to come off, so it cannot walk as well. Fit a physical switch that cuts servo power: **if the controller disconnects, the wheels keep turning at the last speed** ([bench test](hardware/tracks/bench-test.md)). `saddle.stl` belongs to an older ride-on version and is not needed |
| **Charging dock**<br>[`hardware/dock/stl/`](hardware/dock/stl/), [tag PDF](hardware/dock/tags/dock_tags_A_v1_A4.pdf) | About 520 g of PLA or PETG (required parts, estimate), pogo pins, brass strips, a 5 V supply, and a contact plate added to the duck's back | Only tried with 5 V passed straight through. The detect-before-power circuit and the [15 V fast charging](docs/adr/ADR-0038-pd-15v-fast-charging.md) in the documents are still designs; do not simply switch to 15 V |
| **Round-display eyes**<br>[`robot/eyes/`](robot/eyes/README.md), [wiring and part choice](hardware/expression_mods/gc9a01_eyes.md) | Two 1.28-inch GC9A01 displays (SPI), a Raspberry Pi, Python, and numpy. The eye program runs on its own and does not need Nous | The eye holes in the original head are too small (25 mm, while the visible area of the display is 32.4 mm), so you need the [new head shell](hardware/head_shell/README.md). Only tried on a Pi 4 |
| **Assembly guide for the original duck (Chinese)**<br>[`Open_Duck_Mini_v2_Assembly_Guide_zh-TW.md`](docs/build_log/Open_Duck_Mini_v2_Assembly_Guide_zh-TW.md) | The original v2 parts | Compiled from the upstream documents; upstream is authoritative for the actual steps |

## Current status (2026-12-27)

| Item | Status |
|---|---|
| Body | All 51 original printed parts are done ([progress](docs/build_log/print_status.md)). It is now the legless version: the upper body and new head shell on the tracked base |
| Computing | One Raspberry Pi 4 runs all on-board software, replacing the original Pi Zero 2 W ([ADR-0008](docs/adr/ADR-0008-single-board-pi4.md)); Nous runs on a separate Mac |
| Used on the duck | Voice conversation, eyes, turning the head towards a voice, short moves by voice, asking about charging |
| On the duck, but never driven | Tap the map to go, and navigation as updated on 12-26 |
| Written, off by default | Tag alignment for automatic docking, the duck light switch, the wake-someone-up errand ([ADR-0035](docs/adr/ADR-0035-wake-errand-unattended.md)) |
| Being observed | Letting the model decide for itself where to look, what to say, and what to do ([ADR-0036](docs/adr/ADR-0036-duck-autonomy.md)). For now it only records what it would do and does not act |
| Known problems | No collision avoidance; the BNO055 connector is unreliable and waiting for a new ribbon cable; the formal floor test ([T7](hardware/tracks/bench-test.md)) has not been done; whether the Pi's separate power supply has been installed is unconfirmed |

For the next phases see the [roadmap](docs/roadmap.md). For what happened each day see the [development log](docs/devlog/README.md) (an interactive page: download it and open it in a browser).

## Division of work

- **Nous (Mac mini)**: voice, vision, memory, decisions.
- **Duck (a single Pi 4)**: motion, safety, localization and navigation, audio capture and playback, the wake word, face detection. Safety decisions such as falls, overheating, low voltage, and lost connections are made only on the duck and do not depend on Nous or the network.
- The two sides communicate only through the versioned JSON Schemas in [`protocol/`](protocol/README.en.md).

See the [architecture](docs/architecture.md) and [ADR-0001](docs/adr/ADR-0001-duck-role-in-nous.md).

## Directories

| Path | Contents |
|---|---|
| [`assembly_viewer/`](assembly_viewer/README.md) | ① Offline single-HTML 3D assembly viewer |
| [`protocol/`](protocol/README.en.md) | ② duck-link protocol (JSON Schema): the only interface between the duck and Nous |
| [`robot/`](robot/README.md) | ③ On-board software (Python): [`duckd/`](robot/duckd/README.md) main program, [`tracks/`](robot/tracks/README.md) tracks, [`navigation/`](robot/navigation/README.md) navigation, [`perception/`](robot/perception/README.md) vision, [`audio/`](robot/audio/README.md) sound, [`eyes/`](robot/eyes/README.md) eyes, [`settings/`](robot/settings/README.md) settings page, [`servo_console/`](robot/servo_console/README.md) console, [`deploy/pi4/`](robot/deploy/pi4/README.md) SD card and deployment |
| [`nous_adapter/`](nous_adapter/README.en.md) | ④ `app.duck.*` tools and terminal for the Nous side (TypeScript) |
| [`sim/`](sim/README.md) | ⑤ MuJoCo simulation: whole-body walking, home navigation, looking at the speaker |
| [`hardware/`](hardware/README.md) | ⑥ Hardware modifications: tracks, dock, head shell, outer shells, eyes, sensors, wiring |
| [`tools/`](tools/README.md) | Development tools |
| [`docs/adr/`](docs/adr/README.md) | Architecture decision records, up to ADR-0039 |
| [`docs/tech_background.md`](docs/tech_background.md) | Technical background (Traditional Chinese): ten areas to know for building this duck, where each is used, and how far it has been verified |
| [`docs/validation/`](docs/validation/README.md) | Real-robot and test records, 119 of them |
| [`docs/requirements/`](docs/requirements/README.md) | Requirements: mobile companion, follow me, low-battery return |
| [`docs/companion/`](docs/companion/README.md) | Design and progress of the companion features |
| [`docs/devlog/`](docs/devlog/README.md) | Development log and 16 steps for rebuilding the duck in order |
| [`docs/build_log/`](docs/build_log/README.md) | Records of printing, procurement, assembly, and servo setup |
| [`docs/handoff/`](docs/handoff/README.md) | Handoff material from the start of the project and the upstream BOM |

## Main hardware

- **Servos**: Feetech STS3215-C001 (7.4 V, 1:345) × 14. Original IDs: right leg 10–14, left leg 20–24, neck and head 30–33. The legless version keeps the 4 head and neck servos and the 4 hip servos (hips locked, torque off), and two ankle servos become the track drives (left 40, right 41).
- **Computing and control**: Raspberry Pi 4, Waveshare bus servo board, BNO055 IMU.
- **Head**: two 1.28-inch GC9A01 round displays, a Waveshare AR0144 stereo camera, a reSpeaker XVF3800 four-microphone array, a USB speaker. The original antennas are not fitted.
- **Power**: 2S 21700 batteries, and a charging dock with contacts on the duck's back.

For the original parts see the [upstream BOM](docs/handoff/upstream_bom.csv).

## Dependencies

The on-board runtime uses [apirrone/Open_Duck_Mini_Runtime](https://github.com/apirrone/Open_Duck_Mini_Runtime) (`v2`), installed with pip from git at a pinned commit. It is not forked for now.

## Licensing as it stands

The [`LICENSE`](../LICENSE) in the repo root is upstream's Apache-2.0. `nous_duck/` currently has no separate license statement. Third-party models and packages are listed in each module's README, for example [audio](robot/audio/README.md#第三方) and [vision](robot/perception/README.md#第三方).

## Syncing with upstream

```bash
git remote add upstream https://github.com/apirrone/Open_Duck_Mini.git   # first time only
git fetch upstream
git merge upstream/v2
bash nous_duck/tools/check_upstream_untouched.sh upstream/v2
```
