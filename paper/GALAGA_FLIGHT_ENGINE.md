# How Galaga Moves Its Fleet: Inside the Flight-Path Engine

*November 2026*

## Summary

Galaga (Namco, 1981) moves every enemy with a dedicated processor running a tiny curve-drawing language. Galaxian (1979) moved its aliens with hand-coded routines on its single CPU. Galaga's second Z80 spends its whole frame interpreting short scripts of three-byte tokens. Each token says "turn at this rate, move at these speeds, for this many frames", so a loop-the-loop, a swoop or an S-bend is a few bytes of data rather than a block of code.

On top of that sit decision tokens. They aim a dive at the player, pick a branch, and home in on a formation slot that is itself moving. The formation drifts side to side while waves arrive, then breathes in and out. Each element follows its own bitmap so that the outer columns travel further than the inner ones.

This paper walks through that machinery using the commented disassembly and a Python port that runs the original data straight from the ROMs. Every path plot was produced by that port playing the game's own flight scripts. The dots and lines are enemy positions sampled every frame, not hand-drawn curves.

## Contents

1. [Three CPUs, one shared RAM](#three-cpus-one-shared-ram)
2. [The flight-path interpreter: a bytecode for curves](#the-flight-path-interpreter-a-bytecode-for-curves)
3. [Decision tokens: aiming, branching and homing](#decision-tokens-aiming-branching-and-homing)
4. [The formation: 16 numbers that move 40 enemies](#the-formation-16-numbers-that-move-40-enemies)
5. [Stage 1: five waves of eight](#stage-1-five-waves-of-eight)
6. [Dives: who attacks, how, and where the bombs go](#dives-who-attacks-how-and-where-the-bombs-go)
7. [Tractor beam and capture](#tractor-beam-and-capture)
8. [Challenge stages: the same engine, just choreography](#challenge-stages-the-same-engine-just-choreography)
9. [Galaxian versus Galaga](#galaxian-versus-galaga)
10. [Method and sources](#method-and-sources)

## Three CPUs, one shared RAM

Galaga splits the work across three Z80s at 3.072 MHz that share a block of RAM. The main CPU decides what should happen, the sub CPU makes things move, and the sound CPU plays the music.

| CPU | ROM | What it does each frame |
| --- | --- | --- |
| Main | gg1_1b to gg1_4b (16 KB) | Builds the attack-wave tables, launches enemies, picks divers and escorts, runs the formation drift and breathing, the tractor beam, bombs, scoring and game flow |
| Sub | gg1_5b (4 KB) | The flight-path interpreter for every flying enemy, rocket movement, and all hit detection |
| Sound | gg1_7b (4 KB) | Plays music and effects through the waveform chip, twice per frame |

The two halves meet in a **motion queue** of 12 slots, 20 bytes each. To make an enemy fly, the main CPU fills a free slot with:

- a pointer into the sub CPU's ROM where its flight script starts
- a start position and heading
- a flag that mirrors the script for enemies entering from the right
- its bomb timer

From then on the sub CPU owns it. So at most 12 enemies fly at once, and most of a slot's 20 bytes hold the running state of one script.

| Slot bytes | Meaning |
| --- | --- |
| 00–01 | Y position, 9.7 fixed point (9 integer bits, 7 fractional) |
| 02–03 | X position, 9.7 fixed point |
| 04–05 | Heading, 10 bits: 1024 steps to a full turn |
| 06–07 | Target Y and X used when homing or diving |
| 08–09 | Pointer to the next token in the flight script |
| 0A, 0B | Speed on the two axes (alternate frames) |
| 0C | Turn rate added to the heading every frame |
| 0D | Frames left on the current token |
| 0E, 0F | Bomb countdown and bomb-enable bits |
| 10 | Which object this slot is flying |
| 11, 12 | Formation offset added while homing |
| 13 | Flags: active, mirrored, homing, diving |

Every enemy also has a two-byte state in a separate object table: resting, rotating into place, flying, exploding or showing a score. Most game logic reads that table, not the slot.

## The flight-path interpreter: a bytecode for curves

A Galaga flight is a script of three-byte **motion tokens**, read by the routine the disassembly calls `f_08D3`. Each token holds three things:

- a pair of speeds, one nibble each
- a turn rate, added to the heading every frame
- a duration in frames

| Byte | Bits | Meaning |
| --- | --- | --- |
| 0 | high nibble, low nibble | Speed along the two axes: one applied on odd frames, the other on even |
| 1 | signed 8 bits | Turn rate: added to the 10-bit heading every frame, negated for mirrored flights |
| 2 | 8 bits | Frames before the next token is read |

Any first byte of 0xEF or above is not a motion token but one of 17 **control tokens**: jump, aim, home, end and so on. The next section covers those.

**How one frame moves a sprite.** The interpreter adds the turn rate to the 10-bit heading (1024 steps to a full circle). It picks one of the two speeds depending on whether the frame is odd or even. Then it splits that speed into a primary and a secondary component:

- The heading's top bits pick which axis is primary and its sign.
- The primary axis moves by the full speed.
- The other axis moves by speed × the heading's position within its 90° quadrant, a linear stand-in for sine and cosine.

Both coordinates are 16-bit fixed point with 7 fractional bits. So a slow turn accumulates smoothly over many frames with no trigonometry tables and no multiply beyond one 8×8.

**The same heading picks the picture.** The same 10-bit heading chooses the sprite: 24 orientations, 15° apart, made from 7 drawn frames plus horizontal and vertical flips. The enemy's artwork always faces the way it flies, for free.

![The 24 orientations and the headings that pick them](images/orientations.png)

Every 15° of heading (about 43 of the 1024 steps) selects the next orientation. Seven drawn frames cover one quarter turn, from facing right (frame 0) to facing up (frame 6). The other three quarters reuse them with horizontal and vertical flips. The markers in this paper are its own simple shapes; the frame and flip rows are what the engine picks.

**Why this is a big step.** A dive, an entry swoop or a challenge-stage figure-of-eight is a dozen bytes of tokens. New patterns are new data, not new code. A mirrored copy for the other side of the screen costs nothing: one flag negates every turn rate.

![One bee dive, coloured by motion token](images/token_script.png)

One bee dive is nine motion tokens. For example, token 1 turns +24 steps a frame for 30 frames to peel off; token 2 flies straight for 52 frames; tokens 6 and 7 bend the loop at the bottom (−6 and −8 a frame); tokens 8 and 9 climb back to the slot.

## Decision tokens: aiming, branching and homing

The control tokens turn a fixed curve into behaviour that reacts to the player and the formation. All 17 are handled in the interpreter's jump table:

| Token | What it does |
| --- | --- |
| FF | End: the enemy leaves play (challenge-stage fly-throughs, bonus clones) |
| FE | Breaking formation: reads the fighter's X and picks one of 8 durations, so the next turn ends pointing at you |
| FD | Jump to another part of the script |
| FC | Dive: set a target height; the token ends when the enemy reaches it |
| FB | Head home: work out the heading to its own formation slot and switch on homing |
| FA | Jump, unless the last few enemies are in continuous-bombing mode, which keeps them attacking |
| F9 | Re-enter from the top of the screen at its own column |
| F8 | Wrap: jump the enemy from the bottom to the top of the screen |
| F7 | Branch only for the extra "transient" enemies of later stages |
| F6 | Free flight: set a heading outright |
| F5 | Mark the enemy as flying, so it can collide with the fighter |
| F4 | Capture dive: aim the boss at a point above the fighter and start the tractor-beam task |
| F3 | Aim: pick one of 8 durations from the fighter's X relative to the enemy |
| F2 | Split: spawn a clone that follows another script (bonus bees) |
| F1 | Set height above home, for the return from the top of the screen |
| F0, EF | Branch to harder scripts from stage 8 on |

**Aiming without trigonometry.** The aim tokens (FE, F3) don't compute an angle. They take the fighter's X, clamp it, subtract the enemy's X, and index a table of 8 durations stored right after the token. The same turn rate runs for longer or shorter, so the dive bends more or less towards you. Each script carries its own table, so every enemy type aims with its own character.

**Homing onto a moving target.** FB computes the heading to the enemy's slot with a small routine (`c_0E5B`): an octant test plus one 16-bit divide, giving the 10-bit angle. The formation keeps moving while the enemy flies, so the slot's current offset is added on top of the flight position every frame. That's why the trail curves in so smoothly however far the formation has drifted. Arrival is checked to within one unit on both axes. The enemy then rotates its sprite step by step to face down, and settles.

## The formation: 16 numbers that move 40 enemies

The formation isn't stored as 40 positions. It's 10 column X values and 6 row Y values. Every enemy just names its row and column, so moving one number moves a whole row or column of enemies at once.

| Row (top down) | Who sits there | Columns used |
| --- | --- | --- |
| 1 | Captured fighters, above their boss | 4 middle |
| 2 | Bosses | 4 middle |
| 3–4 | Butterflies (red) | 8 middle |
| 5–6 | Bees (yellow) | all 10 |

Each of the 16 coordinates has a fixed origin and an offset. Resting enemies are redrawn from origin + offset every 4 frames, so changing the offsets moves the formation.

**Drift while the waves arrive** (`f_2A90`). Every 4 frames all 10 column offsets step by one pixel. They reverse at ±32 pixels, so the whole block swings left and right as each wave hunts for its moving slots. When the last wave is home, the drift finishes its swing back to centre, and only then does breathing start.

**Breathing** (`f_1DE6`). A counter runs up 0 to 31 and back down every 4 frames, so one full breath takes about 4.2 seconds. Each of the 16 coordinates moves only on frames whose bit is set in that coordinate's bitmap. Every 8 counts a new set of 16 bitmaps is loaded, from 4 sets in ROM. The outermost columns and the bottom rows have bitmaps full of ones, so they move nearly every time. The centre columns move rarely. The left five columns move left, the right five move right, and the rows move down. The block swells outward and downward and then contracts, with the outer edges travelling furthest. It reads as a living swarm, not a sliding grid.

![Breathing: each slot from contracted to expanded](images/breathing.png)

Each arrow runs from a slot's contracted position to its expanded one. The outer columns and lower rows travel furthest, because their bitmaps let them move on more frames.

## Stage 1: five waves of eight

Every stage is five waves of eight, built from a stage table before the first enemy appears (`c_25A2`). Each stage row holds five triplets:

- a byte that adds "transient" extras from stage 4 on
- one control byte for the left member of each pair
- one control byte for the right member

A control byte picks the flight script and the entry point (top centre, or the left or right side), and says whether to mirror. Bit 7 decides between two shapes. With bit 7 set, the right member launches on the same frame as the left, giving the paired, side-by-side waves. With bit 7 clear it waits for the next 8-frame tick, giving a single trailing line.

A fixed list assigns which enemy flies in which wave, in which order. The launcher (`f_2916`) starts the next wave only when every enemy of the previous one has reached its slot. Stage 1 runs like this:

| Wave | Who | Entry | Shape |
| --- | --- | --- | --- |
| 1 | 4 bees + 4 butterflies | Top centre, two columns crossing | Pairs; the groups loop out to opposite sides |
| 2 | 4 bosses + 4 butterflies | Lower left | Trailing line with a loop |
| 3 | 8 butterflies | Lower right | Mirror of wave 2 |
| 4 | 8 bees | Top | Trailing line, looping |
| 5 | 8 bees | Top | Mirror of wave 4 |

The plots below show each wave, with a marker every 8 frames turned to the enemy's heading at that moment, so you can watch it swing through its orientations around each loop.

![Stage 1 attack waves, one panel per wave](images/stage1_waves.png)

All eight members of a wave fly the same script one after another, so each panel shows one member of each type. The straight runs at the end are the homing legs into the moving formation.

## Dives: who attacks, how, and where the bombs go

Once the formation is full, a scheduler (`f_1B65`) launches attackers from three countdown timers: one each for bosses, butterflies and bees. Each ticks every 16 frames. When one reaches zero, the next resting enemy of that type is handed a dive script, unless too many enemies are already flying. The timers reload from stage tables, and the reload values shrink as the stage goes on and the formation thins. So attacks quicken without any explicit difficulty code.

- **Bees** peel off, swing out, dive past the fighter, loop at the bottom of the screen and climb back to their slot.
- **Butterflies** use an aim token to bend their dive towards the fighter. They fly off the bottom of the screen and reappear at the top above their own column, then drop back into place.
- **Bosses** take escorts. The six butterflies directly under the four bosses are the candidate escorts. The scheduler first looks for a boss with two adjacent escorts free, then one, then a lone boss. The escorts get the boss's script, one frame apart, so they fly in tight formation. Shooting a boss in flight is worth more the more escorts it has: 400 alone, 800 with one, 1600 with two.

**The plots below** show one dive of each kind. The last panel replays the same butterfly dive three times, with the fighter on the left, in the middle and on the right. The paths are identical until the aim token, then each bends towards the fighter.

![Bee, butterfly and boss dives, and one dive aimed at three fighter positions](images/dives.png)

**Bombs.** Each flying enemy counts down to a bomb according to bits set in the stage table. Bombs are aimed when dropped: the X distance to the fighter divided by the height above it gives a sideways rate, in 1/32 pixel per frame. Bombs fall 2 and 3 pixels on alternate frames. When fewer enemies remain than a per-stage threshold, the game enters continuous bombing. All three timers drop to 2, the formation's pulsing sound stops, and divers loop straight back into new attacks instead of going home.

## Tractor beam and capture

Every other boss sortie is a capture sortie. That boss flies alone on a different script, and its first control token (F4) aims it. The token rounds the fighter's X to an 8-pixel column and clamps it to the playfield. Then it computes the heading to a fixed height above that column. The boss descends, stops, and turns until it faces down; a separate task (`f_21CB`) waits for its heading to settle. Then the beam starts.

- **The beam is not a sprite.** It's drawn into the character tile layer, one row of six tiles every few frames, growing down from the boss. A second task rewrites the colour of the beam area every 4 frames to make it shimmer.
- **Capture test.** While the beam is fully extended, the game checks whether the fighter's X is within about 27 pixels of the beam's centre. If so, it takes over the fighter: controls off, collisions off. The ship is pulled up a pixel a frame, spinning through its rotation frames. It turns red when it meets the boss.
- **Escape.** Shoot the boss while it's beaming and the beam retracts row by row. A fighter that was being pulled drops back down.
- **Captured.** The boss gets a new script home. The captured ship rides just behind it, then lifts into the slot above the boss. On the next stage it flies in with the last wave.
- **Rescue.** Shoot that boss while it dives with your ship in tow, and the ship is freed. It spins, drops and docks beside your fighter as the double fighter, with two rockets per shot and a wider hit box.

The plot shows a capture sortie: the boss's dive and return path, the area of the screen the beam's tiles covered, and the fighter's path as it was pulled up.

![Capture dive, beam area and the fighter pulled up](images/capture.png)

## Challenge stages: the same engine, just choreography

Stages 3, 7, 11 and every fourth stage after are challenge stages. They use no new code. They are five more waves of eight, built by the same wave builder from a separate table of 8 stage layouts. Their scripts end in the FF token, so instead of homing to a slot each enemy flies its figure and leaves the screen.

The main CPU counts hits per wave of eight and adds a bonus for a full set, and the results screen totals 100 points per hit, or 10,000 for all 40. Everything that makes them look different, such as the crossing loops and the tight ovals, is flight-script data. That's the strongest evidence for the design: new stages cost bytes, not code.

The plot shows challenge stage 3, wave by wave. Enemies leave off the sides and the bottom, where the paths stop.

![Challenge stage 3, wave by wave](images/challenge3.png)

## Galaxian versus Galaga

Galaga turned Galaxian's hand-coded attacks into data. The Galaxian column below is from general knowledge of that game, not from a disassembly. Check it against the earlier Galaxian paper before publishing.

| | Galaxian (1979) | Galaga (1981) |
| --- | --- | --- |
| Processors | One Z80 does everything | Three Z80s: game logic, motion and hit detection, sound |
| How enemies move | Routines in code steer each diver frame by frame | A bytecode interpreter plays 3-byte motion tokens; patterns are data |
| Heading and sprite | Fewer orientations, chosen by code | 10-bit heading (1024 steps); 24 sprite orientations picked from it automatically |
| Arrival | Starts with all aliens already in place | 5 waves fly in on scripted curves and home onto moving slots |
| Formation motion | The block sways side to side | Drifts while waves arrive, then breathes, each of 16 coordinates on its own bitmap |
| Aiming | Divers steer towards the player | Aim tokens pick from 8 per-script durations by the fighter's X |
| Group attacks | Flagship with up to two escorts | Boss with up to two escorts in lock-step, plus capture sorties |
| Interaction | Shoot or be shot | Tractor beam, capture, rescue, double fighter |
| Bonus content | None | Challenge stages, each a new set of flight scripts |
| Enemies flying at once | Limited by the code's per-diver slots | 12 motion-queue slots, shared by all enemy types |

## Method and sources

Everything here comes from reading the commented disassembly and from a Python port that follows it routine by routine. The port reads every table and flight script straight from a MAME `galaga` (rev B) ROM set at run time. Routine names in this paper, such as `f_08D3` and `c_25A2`, are the disassembly's labels.

The path plots were made by running that port headless and recording each enemy's screen position every frame:

- Plots are drawn in the 224×288 upright screen.
- A filled dot marks where an enemy appears.
- A square marks where it settles.
- A faint dotted segment marks a wrap from the bottom of the screen to the top.
- The fighter (triangle) was held still and made invulnerable, so that waves and dives could run in full.

Markers are placed every 8 to 10 frames and turned to the engine's 10-bit heading, snapped to its 24 steps. They are simple shapes drawn for this paper, one per enemy type, not the game's artwork.

Sources:

- [Galaga disassembly (hackbar/galaga)](https://github.com/hackbar/galaga)
- [MAME source (mamedev/mame)](https://github.com/mamedev/mame), for the video, sound and 54xx hardware details
