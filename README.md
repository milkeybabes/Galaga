# Galaga (1981) — a native Python arcade study

**Local audio edition:** This personal-use archive includes `power_on.wav` and `player_explosion.wav`, captured from MAME at 48 kHz, 16-bit mono. Both are optional and excluded by `.gitignore`; do not publish these recordings without reviewing redistribution rights. Runtime Python files are unchanged from v24-wav2.

**Standalone Python translation of Namco's Galaga, developed through disassembly study, AI-assisted programming and frame-by-frame comparison with MAME.**

This project explores how the original arcade game works. Rather than running Z80 machine code in an emulator, it translates the game routines into Python and preserves the original data-driven flight engine, object states and integer arithmetic wherever practical.

The objective is not simply to create something that looks like Galaga. It is to understand the original engineering and reproduce its behaviour as closely as reasonably possible.

> **Release status:** v24 is the frozen functional baseline; v24-wav2 adds optional recorded player-explosion and power-on diagnostic audio only. No MAME installation, external ROM set or CPU firmware is required to run it. The included game data and artwork are derived from the original game; standalone operation does not establish redistribution permission. See [Rights and distribution](#rights-and-distribution) before publishing this package.

## Running the game

Python 3 with [pygame-ce](https://pyga.me/) is required. Development and Windows play testing used Python 3.14.3 and pygame-ce 2.5.8.

```sh
python -m pip install -r requirements.txt
python galaga.py
```

Windows users can also double-click `runme.bat` after installing the dependency. The game begins with its simulated power-on diagnostics, followed by the attract sequence. Insert a coin and select one or two players to start.

### Controls

| Key | Function |
| --- | --- |
| `5` | Insert coin |
| `1` / `Enter` | One-player game (one credit) |
| `2` | Alternating two-player game (two credits) |
| Left / Right | Move fighter |
| Left Ctrl / Space / Z / X | Fire |
| `F3` | Reset to power-on |
| `F5` / P | Pause |
| `F8` | Start / stop AVI recording |
| `F9` / M | Mute / unmute |
| `F10` | Toggle optional cabinet bezel |
| `F11` | Toggle fullscreen |
| `F12` | Save screenshot |
| Esc | Exit |

For high-score initials, use left/right to select a letter and fire to confirm. The local best-five scores are saved in `highscores.json`.

The game is rendered at its original upright resolution of **224 × 288**, with a nominal refresh rate of **60.606 Hz**. The bezel is off by default and does not affect the game logic. If `bezel.png` is absent, the normal display still works.

### Command-line options

```sh
python galaga.py --help
python galaga.py --version
python galaga.py --scale 4
python galaga.py --rank 3
```

`--scale` defaults to 3. Difficulty rank values are `3` = A (factory default), `0` = B, `1` = C, `2` = D. `--seed` optionally fixes the Python random seed for reproducible experiments.

## Features

- Original data-driven enemy entry waves, attack dives, bombing, formation drift and breathing.
- Challenging stages, scoring, bonus lives, graphical stage tokens and remaining-life indicators.
- Tractor-beam capture, captured-fighter rescue and dual-fighter play.
- One- and two-player games with independent player state, animated formation changeover and breathing during the transition.
- Power-on memory-test patterns, score demonstration, scripted attract gameplay, capture/rescue demonstration and Galactic Heroes table.
- Reconstructed Namco 05xx star generator, character and sprite colour lookup, and waveform-based sound driver.
- Optional cabinet artwork, native-resolution video recording and frame-indexed diagnostic traces.

### Optional original sound recordings

For local use, place an isolated `player_explosion.wav` alongside `galaga.py` (48 kHz, mono, signed 16-bit PCM). The game loads it automatically, plays it at the existing ship-hit trigger, and uses the synthesized explosion if the file is missing or invalid. The original waveform driver still handles all other sounds. The explosion recording is not bundled; it can be captured separately from MAME using the original Namco 54xx sound request. Place `power_on.wav` alongside `galaga.py` to restore the diagnostic sound, triggered at the start of the crosshatch (frame 714, aligned to the reference AVI). It plays on a separate mixer channel, honours mute/pause and restarts on F3. If absent, diagnostics remain silent. Both WAV files are optional, ignored by Git, and intended for local use. No MAME installation or ROM is needed to play the game. Do not redistribute the recorded effects without reviewing the rights.

## How the original game works

Galaga divides its work across three Z80 processors: game control, enemy motion and collision processing, and sound. The port retains many original routine names and RAM-style structures so that readers can follow the commented disassembly alongside Python without needing to emulate the processors themselves.

### A miniature flight language

The sub-CPU's motion interpreter (`f_08D3`) uses a queue of twelve 20-byte motion records. A flight path consists of compact instructions containing alternating speed magnitudes, a signed turn rate and duration, interspersed with control tokens for branching, aiming, homing and capture.

Instead of using floating-point trigonometry, the original engine integrates fixed-point positions and a 10-bit heading using integer arithmetic. The heading also selects the sprite orientation. A new dive can be expressed as a short script instead of an entirely new movement routine.

[![One bee dive coloured by flight token](paper/images/token_script.png)](paper/GALAGA_FLIGHT_ENGINE.md)

### Moving a whole formation

Ten column coordinates and six row coordinates describe the formation, including the row reserved for captured fighters. Each resting enemy references a row and column. As the bitmap-driven offsets change, the fleet expands and contracts without maintaining separate breathing trajectories for every alien.

During two-player changeover, the same row coordinates are shifted vertically while the breathing and sprite-animation tasks continue. It is a particularly elegant reuse of the existing object-management code.

### A scripted demonstration, not a modern AI pilot

The attract fighter follows the original movement tables (`d_1928`, `d_1887`, `d_181F`) interpreted by a translation of `f_1700`. The training sequence, enemy attacks and capture demonstration run through the normal game mechanics. The power-on display similarly generates diagnostic memory patterns instead of playing a video.

## Technical paper

**[How Galaga Moves Its Fleet: Inside the Flight-Path Engine](paper/GALAGA_FLIGHT_ENGINE.md)**

The accompanying illustrated paper goes into the flight bytecode, decision tokens, motion-queue layout, sprite orientation, formation geometry, attack waves, dives, tractor beam and challenge-stage choreography. Its seven figures are generated from sampled flight paths, with explanatory markers rather than copied sprite artwork.

The research plots were produced using an earlier ROM-dependent version of the port, as described in the paper. The current runtime uses standalone data instead. The article's Galaxian comparison is explicitly provisional; it is not a verified Galaxian disassembly study.

## What the verification uncovered

MAME served as an independent behavioural reference, not a runtime component. Development used the Namco revision B parent set, native-resolution AVI captures and targeted, read-only RAM tracing.

Three examples illustrate why visual similarity alone is insufficient:

- **Starfield:** the four star banks switch independently of scrolling. The original 05xx generator was reconstructed rather than substituted with random dots, and the opening star pixels were compared against MAME.
- **Enemy bombs:** the original main CPU may retire a newly created bomb using the previous hardware-buffered sprite coordinates. Ordered memory-write traces distinguished this from incorrect countdown or difficulty settings. The attract scheduler models the observed ordering.
- **Dual-fighter rockets:** a clipped rocket at the left edge is a genuine register-level quirk: a rocket's X position is cleared while its doubling attribute remains set. The port reproduces the behaviour through register handling rather than drawing an extra decorative projectile.

Earlier corrections also included the adjacent sprite colour byte on an enemy's fatal hit, formation animation during player changes, and separate character/sprite reveal timing.

### Reproducing comparisons

The optional recorder and trace are retained because they are useful educational tools, not required components of normal play.

```sh
python galaga.py --avi attract.avi --trace attract.csv --frames 7274 --seed 0
```

This records 7,274 unpaused rendered frames and exits. The CSV identifies the actual build and AVI index and contains RGB checksums, attract-state counters and selected working sprite, rocket and bomb registers. Use a fresh high-score file (or none) and do not insert coins when comparing the factory attract sequence.

AVI output is uncompressed, video-only, native-resolution footage without the bezel or pause overlay. Expect roughly 700 MB per minute; recording stops before the classic AVI 2 GB boundary. No FFmpeg is required to create the recording. `--trace` and `--frames` may also be used without AVI recording.

## Project layout

| File | Purpose |
| --- | --- |
| `galaga.py` | pygame display, starfield, audio output, input and command-line options |
| `engine.py` | Translated game routines, object state, flight interpreter, scoring and collision handling |
| `game_data.py` | Standalone flight/stage tables, decoded graphics, colour and sound data; original addresses retained as identifiers |
| `flow.py` | Credits, player state, stage and death sequences, changeover and high scores |
| `attract.py` | Power-on diagnostics, demonstration scripts and attract-specific scheduling |
| `gfx.py` | Sprite composition, character rendering and stage tokens |
| `sound.py` | Translated waveform sound driver, optional WAV playback and synthesized fallback |
| `avi.py` | Dependency-free native AVI recording |
| `bezel.png` | Optional cabinet artwork |
| `paper/` | Flight-engine article and seven explanatory figures |

## Accuracy and scope

The final v24 attract sequence was visually checked against MAME by the project author, who reported that it matched. That is not a claim of universal pixel-perfect or cycle-accurate equivalence. Development also included deterministic headless tests and targeted register/pixel comparisons. The v24 dual-fighter trace matched both fighter position pairs on 350 of 351 sampled frames; some rocket collision and reuse timing differences remained in the instrumented comparison.

The original parallel CPU execution is modelled at frame granularity, with reference-calibrated task timing in the attract controller. The shared interactive engine does not incorporate every attract-specific scheduling adjustment. The startup diagnostic timing is calibrated, the RAM test operates on Python buffers, and the displayed ROM OK message does not verify real ROMs. The service-mode tests, exact stage-token reveal sound/timing, and full hardware sound fidelity are outside this release. Ship-explosion noise is synthesized unless a locally supplied `player_explosion.wav` is available; no 54xx firmware is executed by Python. Stage 255 wraps to stage 1 rather than entering the arcade's problematic stage zero.

No further gameplay changes are included in this packaging release.

## References and acknowledgements

- **Namco's original Galaga development team (1981)** — for the ingenuity of the motion engine, formation system and hardware/software design.
- [hackbar/galaga](https://github.com/hackbar/galaga) — the commented Z80 disassembly used to study and translate the routines; its README acknowledges the earlier `neiderm/arcade` and `gary-seven/eightysArcade` projects.
- [MAME](https://github.com/mamedev/mame) — the independent behavioural reference and hardware documentation, including Robert Hildinger's [Namco 05xx starfield documentation](https://github.com/mamedev/mame/blob/master/src/mame/namco/starfield_05xx.cpp).
- AI assistance: Claude contributed the initial native Python translation; ChatGPT assisted with standalone conversion, debugging, source investigation, testing and refinement. Human inspection, arcade-conversion experience and comparison with MAME guided the project.

## Rights and distribution

Galaga is an original Namco game. The game name, artwork, music, sound and other protected material belong to their respective rights holders, including Bandai Namco. This independent educational project is not affiliated with or endorsed by them.

There are no complete arcade ROM images, ROM archives or processor firmware files in the runtime package. However, `game_data.py` includes data derived from the original ROMs, including graphics, flight tables and sound sequences, and the optional bezel is third-party artwork. Changing the data's representation does not grant permission to redistribute it. The translated code also depends on work derived from the original program and the upstream disassembly. Review the applicable rights and upstream licensing, and obtain permission or remove/replace protected material where required before distributing publicly. No blanket open-source license is asserted over third-party material.

This project is intended to support the educational study of classic game programming. If a rights holder identifies material of concern, it will be promptly reviewed and removed or amended as appropriate. This acknowledgement does not substitute for permission.
