#!/usr/bin/env python3
"""Standalone Galaga Python port. Run python galaga.py --help."""
import argparse
import csv
import zlib
import atexit
import wave
import sys
from pathlib import Path
from datetime import datetime

try:
    import pygame
except ImportError:
    sys.exit("pygame is required:  pip install pygame")

from gfx import Gfx, STAR_COLOURS, sprite_draw_list, stage_tokens
from flow import Flow
from avi import AVI
from sound import SoundDriver, ExplosionNoise, RecordedExplosion, load_explosion_wav, SAMPLE_RATE

W, H = 224, 288
VERSION = "v24-wav2"
FPS = 60.606060   # Galaga's vertical refresh

TEXT_COLOURS = {"cyan": 0x00, "white": 0x03, "red": 0x04, "yellow": 0x05, "blue": 0x02}


def char_code(ch):
    if ch.isdigit():
        return ord(ch) - 48
    if "A" <= ch <= "Z":
        return ord(ch) - 65 + 0x0A
    return {"©": 0x2e, ".": 0x2a, "-": 0x26}.get(ch, 0x24)


class Stars:
    """Namco 05xx Fibonacci LFSR, using the hardware timing documented by
    Robert Hildinger (MAME starfield_05xx.cpp). Precompute the hit positions
    over one period, then advance the phase instead of clocking every pixel.
    """
    PERIOD = 65535
    SPEED = (1, 2, 3, 4, -3, -2, -1, 0)

    def __init__(self):
        self.stars = []
        reg = 0x7fff
        for i in range(self.PERIOD):
            if reg & 0xfa14 == 0x7800:
                bank = ((reg >> 9) & 2) | ((reg >> 8) & 1)
                colour = (~((reg >> 5 & 7) | (reg << 3 & 24) | (reg << 2 & 32))) & 63
                self.stars.append((i, bank, colour))
            reg = (reg >> 1) | (((reg ^ (reg >> 3) ^ (reg >> 5) ^ (reg >> 10)) & 1) << 15)
        self.phase = 22 * 256
        self.frame = 0
        self.ramp = self.acc = 0

    def update(self, moving, stage=1, reset=False, attract_scroll=False):
        if reset:
            self.phase = 22 * 256
        if attract_scroll:
            # g_main: star control $06, with f_1D76 disabled.
            self.ramp = self.acc = 0
            speed = 6
        elif moving:
            target = 64 + ((min(stage,16)*4) & 0x70)
            self.ramp = min(self.ramp+1,target)
            total = self.acc + self.ramp
            self.acc = total & 63
            speed = (-(total >> 6)-1) & 7
        else:
            self.ramp = self.acc = 0
            speed = 7
        self.phase = (self.phase + self.SPEED[speed]) % self.PERIOD
        self.frame += 1

    def draw(self, surf):
        f = self.frame & 0x1c
        banks = ((f ^ (f >> 1)) >> 3) & 3
        for index, bank, colour in self.stars:
            if bank not in (banks & 1, 2 | (banks >> 1)) or not colour:
                continue
            pos = (index - self.phase) % self.PERIOD
            if pos < 224 * 256:
                y, x = divmod(pos,256)
                surf.set_at((223-y, x+16), STAR_COLOURS[colour])


class Audio:
    """Runs the sound driver at 120 Hz and streams the WSG output to pygame."""
    GAIN = 60

    def __init__(self):
        self.ok = False
        try:
            pygame.mixer.init(SAMPLE_RATE, -16, 1, 1024)
            freq, size, chans = pygame.mixer.get_init()
            self.chans = chans
            self.chan = pygame.mixer.Channel(0)
            self.startup_chan = pygame.mixer.Channel(1)
            self.ok = True
        except Exception as e:  # no audio device: play silently
            print("sound disabled:", e)
        self.drv = SoundDriver()
        self.explosion_samples = None
        path = Path(__file__).with_name("player_explosion.wav")
        if path.is_file():
            try:
                self.explosion_samples = load_explosion_wav(path)
                print("Player explosion: WAV recording")
            except (OSError, EOFError, ValueError, wave.Error) as exc:
                print(f"Player explosion: synthesized fallback ({exc})")
        self.startup_sound = None
        path = Path(__file__).with_name("power_on.wav")
        if self.ok and path.is_file():
            try:
                # Validate the sample, then let SDL convert it to the mixer format.
                load_explosion_wav(path)
                self.startup_sound = pygame.mixer.Sound(str(path))
                print("Power-on diagnostics: WAV recording")
            except (OSError, EOFError, ValueError, wave.Error, pygame.error) as exc:
                print(f"Power-on diagnostics: sound unavailable ({exc})")
        self.boom = self.new_explosion()
        self.pending = bytearray()
        self.muted = False

    def startup_frame(self, trigger, paused):
        """Independent 54xx diagnostic sample; does not touch game sound state."""
        if not self.ok or self.startup_sound is None:
            return
        self.startup_chan.set_volume(0.0 if self.muted else 1.0)
        if trigger:
            self.startup_chan.play(self.startup_sound)
        if paused:
            self.startup_chan.pause()
        else:
            self.startup_chan.unpause()

    def reset_startup(self):
        if self.ok:
            self.startup_chan.stop()

    def new_explosion(self):
        if self.explosion_samples is not None:
            return RecordedExplosion(self.explosion_samples)
        return ExplosionNoise()

    def frame(self, eng, running):
        if eng.fx[0x19]:
            eng.fx[0x19] = 0
            self.boom.trigger()
        if not self.ok:
            if running:
                for _ in range(2):
                    self.drv.nmi(eng.fx, eng.mv_signage)
            return
        samples = []
        n = SAMPLE_RATE // 120
        for _ in range(2):
            chunk = []
            if running:
                self.drv.nmi(eng.fx, eng.mv_signage)
                self.drv.render(n, chunk)
                if self.explosion_samples is not None:
                    # Recorded PCM is already at the output level, not WSG units.
                    chunk = [v * self.GAIN for v in chunk]
                    self.boom.mix(chunk)
                else:
                    self.boom.mix(chunk)
            else:
                chunk = [0] * n
            samples += chunk
        g = 0 if self.muted else (1 if self.explosion_samples is not None else self.GAIN)
        out = bytearray()
        for x in samples:
            v = max(-32767, min(32767, x * g))
            b = v.to_bytes(2, "little", signed=True)
            out += b * self.chans
        self.pending += out
        frame_bytes = len(out)
        cap = frame_bytes * 15                  # keep latency under ~1/4 s
        if len(self.pending) > cap:
            del self.pending[:len(self.pending) - cap]
        if len(self.pending) >= frame_bytes * 2:
            if not self.chan.get_busy():
                self.chan.play(pygame.mixer.Sound(buffer=bytes(self.pending)))
                self.pending = bytearray()
            elif self.chan.get_queue() is None:
                self.chan.queue(pygame.mixer.Sound(buffer=bytes(self.pending)))
                self.pending = bytearray()


class Display:
    def __init__(self, gfx):
        self.gfx = gfx
        self.spr = {}
        self.chr = {}

    def sprite(self, key):
        s = self.spr.get(key)
        if s is None:
            w, h, buf = self.gfx.sprite(*key)
            s = pygame.image.frombuffer(buf, (w, h), "RGBA").convert_alpha()
            self.spr[key] = s
        return s

    def char(self, code, colour):
        k = (code, colour)
        s = self.chr.get(k)
        if s is None:
            w, h, buf = self.gfx.char(code, colour)
            s = pygame.image.frombuffer(buf, (w, h), "RGBA").convert_alpha()
            self.chr[k] = s
        return s

    def text(self, surf, row, col, txt, colour):
        c = TEXT_COLOURS.get(colour, colour)
        for i, ch in enumerate(txt):
            if ch != " ":
                surf.blit(self.char(char_code(ch), c), ((col + i) * 8, row * 8))

    def number(self, surf, row, right_col, value, colour, min_digits=2):
        s = str(value).rjust(min_digits, "0")
        self.text(surf, row, right_col - len(s) + 1, s, colour)


def main():
    ap = argparse.ArgumentParser(description="Galaga (Python port)")
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--rank", type=int, default=3, choices=range(4),
                    help="DIP difficulty: 3=A easy (factory), 0=B, 1=C, 2=D")
    ap.add_argument("--avi", type=Path, help="Record native 224x288 video from launch")
    ap.add_argument("--version", action="version", version="Galaga Standalone " + VERSION)
    ap.add_argument("--frames", type=int, help="Stop after this many unpaused rendered frames")
    ap.add_argument("--trace", type=Path, help="Write frame-indexed CSV from the actual render/AVI path")
    ap.add_argument("--seed", type=int, help="Optional fixed random seed")
    args = ap.parse_args()
    if args.frames is not None and args.frames < 1:
        ap.error("--frames must be positive")
    print(f"Galaga Standalone {VERSION} | {Path(__file__).resolve()}")
    trace = None
    if args.trace:
        trace_file = args.trace.open("w", newline="", encoding="utf-8")
        atexit.register(trace_file.close)
        trace = csv.writer(trace_file)
        trace.writerow(["build", "video_index_0", "tick_1", "avi_index_0", "attract_clock", "state", "phase", "phase_tick", "engine_frame", "star_phase", "game_over", "fighter_visible", "alien_count", "rocket_count", "rgb_crc32", "bomb_states_hex", "bomb_positions_hex", "bomb_ctrl_hex", "bomb_rates_hex", "two_ship", "move_flag", "task14", "task15", "script_pc", "script_timer", "ship_rocket_states_hex", "ship_rocket_positions_hex", "ship_rocket_ctrl_hex", "ship_rocket_codes_hex", "rocket_attributes_hex"])

    pygame.mixer.pre_init(SAMPLE_RATE, -16, 1, 1024)
    pygame.init()
    pygame.display.set_caption("GALAGA")
    window = pygame.display.set_mode((W * args.scale, H * args.scale))
    screen = pygame.Surface((W, H))
    gfx = Gfx()
    disp = Display(gfx)
    stars = Stars()
    score_path = Path(__file__).with_name("highscores.json")
    flow = Flow(rank=args.rank, seed=args.seed, score_path=score_path)
    bezel_path = Path(__file__).with_name("bezel.png")
    bezel = pygame.image.load(str(bezel_path)).convert() if bezel_path.exists() else None
    bezel_on = False
    last_engine = flow.eng
    last_state = flow.state
    hud_frame = 0
    clock = pygame.time.Clock()
    audio = Audio()
    fullscreen = False
    paused = False
    fire_keys = (pygame.K_z, pygame.K_SPACE, pygame.K_LCTRL, pygame.K_x)

    recorder = AVI(args.avi) if args.avi else None
    video_index = 0
    while True:
        fire = False
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    return
                if ev.key in (pygame.K_RETURN, pygame.K_1):
                    flow.press_start(1)
                if ev.key == pygame.K_2:
                    flow.press_start(2)
                if ev.key == pygame.K_5:
                    flow.coin()
                if ev.key == pygame.K_F3:
                    flow = Flow(rank=args.rank, seed=args.seed, score_path=score_path)
                    stars = Stars()
                    last_state = "boot"
                    hud_frame = 0
                    paused = False
                    audio.reset_startup()
                if ev.key == pygame.K_F8:
                    if recorder is not None:
                        recorder.close(); recorder = None
                        pygame.display.set_caption("GALAGA")
                    else:
                        path = Path(__file__).with_name(datetime.now().strftime("galaga_%Y%m%d_%H%M%S_%f.avi"))
                        recorder = AVI(path)
                        pygame.display.set_caption("GALAGA [REC]")
                if ev.key == pygame.K_F10 and bezel is not None:
                    bezel_on = not bezel_on
                    if not fullscreen:
                        window = pygame.display.set_mode((int(H*args.scale*16/9),H*args.scale) if bezel_on else (W*args.scale,H*args.scale))
                if ev.key == pygame.K_F12:
                    pygame.image.save(window, str(Path(__file__).with_name(datetime.now().strftime("galaga_%Y%m%d_%H%M%S_%f.png"))))
                if ev.key in fire_keys:
                    fire = True
                if ev.key in (pygame.K_p, pygame.K_F5):
                    paused = not paused
                if ev.key in (pygame.K_m, pygame.K_F9):
                    audio.muted = not audio.muted
                if ev.key == pygame.K_F11:
                    fullscreen = not fullscreen
                    if fullscreen:
                        window = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
                    else:
                        window = pygame.display.set_mode((int(H*args.scale*16/9),H*args.scale) if bezel_on else (W*args.scale,H*args.scale))
        keys = pygame.key.get_pressed()
        if not paused:
            flow.set_input(keys[pygame.K_LEFT], keys[pygame.K_RIGHT], fire)
            flow.tick()
            eng = flow.eng
            hud_frame += 1
            moving = (flow.state == "attract" and not flow.credits and bool(eng.sposn[0x62])) or flow.state in ("playing", "stage_intro", "ready", "swap_ready", "clear", "demo") and bool(eng.sposn[0x62]) and not eng.restart_flag
            if flow.state != "boot":
                if last_state == "boot":
                    stars = Stars()  # 05xx enable/reset at power-on exit
                attract_scroll = flow.state == "attract" and not flow.credits
                stars.update(moving, eng.p["stgctr"], reset=flow.state == "player1" and last_state != "player1" and flow.active == 0 and not eng.p["stgctr"], attract_scroll=attract_scroll)
            last_state = flow.state
        if flow.eng is not last_engine:
            audio.drv = SoundDriver()
            audio.boom = audio.new_explosion()
            audio.pending.clear()
            if audio.ok:
                audio.chan.stop()
            last_engine = flow.eng
        # The original sound begins at the diagnostic crosshatch transition.
        # Trigger once at grid t=0; a paused frame must not retrigger it.
        audio.startup_frame(not paused and flow.state == "boot" and
                            flow.boot.phase == "grid" and flow.boot.t == 0, paused)
        audio.frame(flow.eng, not paused and flow.state not in ("boot", "initials"))

        eng = flow.eng
        screen.fill((0, 0, 0))
        if stars.frame >= 2:
            stars.draw(screen)
        visible_sprites = []
        if flow.state not in ("boot", "initials", "handoff") and not (flow.state == "attract" and (flow.credits or flow.attract.phase == "demo_latch")):
            visible_sprites = sprite_draw_list(eng)
            for code, color, fx, fy, sx, sy, x, y in visible_sprites:
                screen.blit(disp.sprite((code, color, fx, fy, sx, sy)), (x, y))
        # playfield tile layer (tractor beam), drawn over sprites as on the PCB
        if flow.state not in ("boot", "initials", "handoff") and not (flow.state == "attract" and flow.credits):
            tiles, tcol = eng.tiles, eng.tcolor
            for o in range(0x40, 0x3C0):
                code = tiles[o]
                if code != 0x24:
                    r, c = (o - 0x40) & 0x1F, 27 - ((o - 0x40) >> 5)
                    screen.blit(disp.char(code & 0x7F, tcol[o] & 0x3F), (c * 8, (r + 2) * 8))
        # HUD (top two and bottom two tile rows)
        blink = not (hud_frame & 16)
        if blink or flow.active != 0 or flow.in_attract:
            disp.text(screen, 0, 2, "1UP", "red")
        disp.text(screen, 0, 9, "HIGH SCORE", "red")
        if flow.players:
            disp.number(screen, 1, 5, flow.players[0].score, "white")
        elif flow.state == "demo":
            disp.number(screen, 1, 5, eng.score, "white")
        disp.number(screen, 1, 16, flow.hiscore, "white")
        if len(flow.players)==2:
            if blink or flow.active != 1:
                disp.text(screen,0,23,"2UP","red")
            disp.number(screen,1,26,flow.players[1].score,"white")
        if flow.in_attract or flow.state == "player1":
            disp.text(screen,35,1,f"CREDIT {flow.credits}","white")
        if flow.state == "attract" and flow.credits:
            ship = disp.sprite((6, 9, 0, 0, 0, 0))
            for y in (132,156,180):
                screen.blit(ship,(8,y))
        for row, col, txt, colour in flow.texts:
            disp.text(screen, row, col, txt, colour)
        if not flow.in_attract and flow.state not in ("initials", "player1"):
            reserve = flow.lives - 1 if flow.state not in ("player1",) else flow.lives
            ship = disp.sprite((6, 9, 0, 0, 0, 0))
            for i in range(max(0, min(reserve, 6))):
                screen.blit(ship, (i * 16, H - 16))
            for col, code, palette in stage_tokens(eng.p["stgctr"]):
                screen.blit(disp.char(code, palette), (col * 8, H - 16))
                screen.blit(disp.char(code + 1, palette), (col * 8, H - 8))
        if flow.state == "attract" and not flow.credits:
            for row,col,code,pal in flow.attract.extra_tiles:
                screen.blit(disp.char(code,pal),(col*8,row*8))
        if flow.state == "boot":
            screen.fill((0,0,0))
            for row in range(36):
                for col in range(28):
                    if row < 2: o = 0x3c0 + row*32 + 29-col
                    elif row >= 34: o = (row-34)*32 + 29-col
                    else: o = 0x40 + (27-col)*32 + row-2
                    if flow.boot.phase != "blank":
                        screen.blit(disp.char(flow.boot.tiles[o]&0x7f,flow.boot.colours[o]&0x3f),(col*8,row*8))
            if flow.boot.phase == 'ok':
                disp.text(screen,4,6,'RAM  OK',3)
                disp.text(screen,6,6,'ROM  OK',3)
        if not paused:
            if recorder is not None or trace is not None:
                rgb = pygame.image.tobytes(screen, "RGB")
                avi_index = len(recorder.entries) if recorder is not None else ""
                if recorder is not None and not recorder.add(rgb):
                    recorder = None
                    pygame.display.set_caption("GALAGA")
                    avi_index = ""
                if trace is not None:
                    drawn = [s for s in visible_sprites if s[-2] < W and s[-1] < H and s[-2]+16*(s[5]+1)>0 and s[-1]+16*(s[4]+1)>0]
                    fighter = any(s[0]==6 and s[-1]>=250 for s in drawn)
                    rockets = sum(s[0] in (0x30,0x31,0x33) and s[1]==9 for s in drawn)
                    aliens = sum(s[0] in range(8,0x30) for s in drawn)
                    trace.writerow([VERSION, video_index, hud_frame, avi_index, flow.attract.info_clock, flow.state, flow.attract.phase, flow.attract.t, eng.frame[0], stars.phase, int(any(t[2]=="GAME OVER" for t in flow.texts)), int(fighter), aliens, rockets, f"{zlib.crc32(rgb):08x}", eng.obj[0x68:0x78].hex(), eng.sposn[0x68:0x78].hex(), eng.sctrl[0x68:0x78].hex(), eng.b92B0.hex(), eng.p["two_ship"], eng.b92A0[3], eng.task0[0x14], eng.task0[0x15], getattr(flow.attract.script,"pc",""), getattr(flow.attract.script,"timer",""), eng.obj[0x60:0x68].hex(), eng.sposn[0x60:0x68].hex(), eng.sctrl[0x60:0x68].hex(), eng.scode[0x60:0x68].hex(), eng.b92A0[4:6].hex()])
            video_index += 1
            if args.frames is not None and video_index >= args.frames:
                if recorder is not None:
                    recorder.close()
                if trace is not None:
                    trace_file.flush()
                return
        if paused:
            disp.text(screen, 18, 11, "PAUSE", "yellow")

        if bezel_on:
            ww, wh = window.get_size()
            bw,bh = bezel.get_size()
            sc = min(ww/bw,wh/bh)
            dw,dh = int(bw*sc),int(bh*sc)
            ox,oy = (ww-dw)//2,(wh-dh)//2
            window.fill((0,0,0))
            window.blit(pygame.transform.scale(bezel,(dw,dh)),(ox,oy))
            # Fit native portrait aspect inside the supplied monitor opening.
            gh = int(1060*sc)
            gw = int(gh*W/H)
            window.blit(pygame.transform.scale(screen,(gw,gh)),(ox+(dw-gw)//2,oy+(dh-gh)//2))
        elif fullscreen:
            ww, wh = window.get_size()
            sc = min(ww / W, wh / H)
            scaled = pygame.transform.scale(screen, (int(W * sc), int(H * sc)))
            window.fill((0, 0, 0))
            window.blit(scaled, ((ww - scaled.get_width()) // 2, (wh - scaled.get_height()) // 2))
        else:
            pygame.transform.scale(screen, window.get_size(), window)
        pygame.display.flip()
        clock.tick(FPS)


if __name__ == "__main__":
    main()
