"""
Game flow (attract -> stage intro -> play -> death/respawn -> game over),
modelled on the main CPU's background loop in game_ctrl.s. Independent of any
display library so it can run headless for testing.
"""
from engine import Engine, FIGHTER
from attract import Boot, Attract
import json
from pathlib import Path


class Flow:
    def __init__(self, rank=3, seed=None, score_path=None):
        self.rank, self.seed = rank, seed
        self.eng = Engine(rank=rank, seed=seed)
        self.state, self.t, self.texts = "boot", 0, []
        self.boot = Boot()
        self.attract = Attract()
        self.credits, self.lives, self.hiscore = 0, 3, 20000
        self.players, self.active = [], 0
        self.score_path = Path(score_path) if score_path else None
        self.records = [(20000, "N.N"), (20000, "A.A"), (20000, "M.M"), (20000, "C.C"), (20000, "O.O")]
        if self.score_path:
            try:
                rows = json.loads(self.score_path.read_text())
                self.records = sorted([(int(v), str(n)[:3]) for v,n in rows], reverse=True)[:5]
            except (OSError, ValueError, TypeError):
                pass
        self.hiscore = max([20000] + [v for v,n in self.records])
        self.pending = []
        self.initials = [0,0,0]
        self.initial_pos = 0
        self.prev_lr = (False,False)

    @property
    def in_attract(self):
        return self.state in ("boot", "attract", "demo")

    def coin(self):
        self.credits = min(99, self.credits + 1)
        if self.in_attract:
            self.attract = Attract()
            self.eng = Engine(rank=self.rank, seed=self.seed)
            self._goto("attract")

    def press_start(self, count=1):
        if self.in_attract and self.credits >= count:
            self.credits -= count
            self._start_game(count)

    def set_input(self, left, right, fire_pressed):
        if self.state == "initials":
            if left and not self.prev_lr[0]:
                self.initials[self.initial_pos] = (self.initials[self.initial_pos]-1)%26
            if right and not self.prev_lr[1]:
                self.initials[self.initial_pos] = (self.initials[self.initial_pos]+1)%26
            if fire_pressed:
                self.initial_pos += 1
                if self.initial_pos == 3:
                    self._save_initials()
            self.prev_lr = (left,right)
            return
        if self.in_attract:
            return
        e = self.eng
        e.left, e.right = left, right
        if fire_pressed:
            e.fire_pressed = True

    def _start_game(self, count):
        self.players = [Engine(rank=self.rank, seed=self.seed) for _ in range(count)]
        for e in self.players:
            e.hiscore = self.hiscore
            e.game_or_demo_init()
        self.active = 0
        self.eng = self.players[0]
        self.eng.fx[0x0B] = 1
        self.lives = self.eng.p["nships"]
        self._goto("player1")

    def _nest_step(self, delta):
        """f_1D32: move six 9-bit home row coordinates, update both MOB banks."""
        e = self.eng
        # Same frame counters and task order as Engine.frame_tick.
        # Task $09 (breathing) and $0A (entry drift) precede $0E
        # (nest changeover) in the original CPU0 dispatcher.
        f0 = e.frame[0] = (e.frame[0] + 1) & 255
        if (f0 & 31) == 1:
            e.frame[2] = (e.frame[2] + 1) & 255
        elif (f0 & 31) == 0:
            e.frame[1] = (e.frame[1] + 1) & 255
            e.frame[2] = ((e.frame[2] | 1) + 1) & 255
        if e.task0[0x09]:
            e.f_1DE6()
        if e.task0[0x0A]:
            e.f_2A90()
        for row in range(20, 32, 2):
            v = ((e.hpos_sp[row+1] << 8) | e.hpos_sp[row]) + delta
            v &= 0x1ff
            e.hpos_sp[row], e.hpos_sp[row+1] = v & 255, v >> 8
        # The original calls c_23E0 for both object banks each frame.
        # Keep its bookkeeping counter from accumulating across the transition.
        count = e.actv_cnt
        e.f_23DD(1)
        e.f_23DD(3)
        e.actv_cnt = count

    def _begin_swap(self):
        self.eng.left = self.eng.right = self.eng.fire_pressed = False
        self._goto("nest_out")

    def _next_player(self):
        self.hiscore = max(self.hiscore, self.eng.hiscore)
        for offset in range(1, len(self.players)+1):
            idx = (self.active+offset)%len(self.players)
            e = self.players[idx]
            if e.p["nships"] > 0:
                self.active, self.eng = idx, e
                self.lives = e.p["nships"]
                e.left = e.right = e.fire_pressed = False
                if not e.p["stgctr"]:
                    self._goto("player1")
                elif not any(not (e.obj[i] & 0x80) for i in range(0, 0x60, 2)):
                    e.restart_flag = 0
                    e.new_stage()
                    self._goto("stage_intro")
                else:
                    e.c_2C00()
                    e.c_12C3(0x3f)
                    # Snap the suspended objects to the off-screen home rows.
                    for i in range(0, 0x60, 2):
                        if e.obj[i] in (1, 2):
                            e._place_home(i)
                    self._goto("nest_in")
                return
        self.pending = sorted([(e.score,i) for i,e in enumerate(self.players) if e.score > 0], reverse=True)
        self._next_initials()

    def _next_initials(self):
        while self.pending:
            score, player = self.pending.pop(0)
            if len(self.records)<5 or score>self.records[-1][0]:
                self.entry = (score,player)
                self.initials, self.initial_pos = [0,0,0],0
                self._goto("initials")
                return
        self.players = []
        self.attract = Attract()
        self.eng = Engine(rank=self.rank, seed=self.seed)
        self.active = 0
        self._goto("attract")

    def _save_initials(self):
        name = ''.join(chr(65+i) for i in self.initials)
        self.records = sorted(self.records+[(self.entry[0],name)], reverse=True)[:5]
        if self.score_path:
            try:
                self.score_path.write_text(json.dumps(self.records))
            except OSError:
                pass
        self._next_initials()

    def _table(self):
        self.texts.append((7,8,"HIGH SCORES","cyan"))
        for i,(score,name) in enumerate(self.records):
            self.texts.append((10+i*2,5,f"{i+1}   {score:6d}   {name}","white"))

    def _goto(self, st):
        self.state = st
        self.t = 0

    def tick(self):
        e = self.eng
        st = self.state
        self.t += 1
        self.texts = []
        if not self.in_attract and self.players:
            self.lives = e.p["nships"]
            self.hiscore = max(self.hiscore, e.hiscore)
        if st == "boot":
            if self.boot.tick(): self._goto("attract")
            return
        if st == "attract":
            if self.credits:
                self.texts.extend([(13,6,"PUSH START BUTTON","cyan"), (17,4,"1ST BONUS FOR 20000 PTS","yellow"), (20,4,"2ND BONUS FOR 70000 PTS","yellow"), (23,4,"AND FOR EVERY 70000 PTS","yellow"), (29,6,"© 1981 NAMCO LTD.","white")])
            else:
                self.attract.tick(self)
            return
        if st == "initials":
            self.texts.extend([(8,5,"ENTER YOUR INITIALS","cyan"),(12,9,f"{self.entry[0]:8d}","white"),(16,11," ".join(chr(65+i) for i in self.initials),"yellow"),(22,4,"ARROWS  FIRE TO SET","white")])
            self.texts.append((16,11+self.initial_pos*2,chr(65+self.initials[self.initial_pos]),"red"))
            if self.t>=1800:
                self._save_initials()
            return
        if st == "nest_out":
            if self.t <= 126:
                self._nest_step(-1)
            else:
                self._next_player()
            return
        if st == "nest_in":
            self.texts.append((18, 10, "READY", "cyan"))
            if self.t <= 126:
                self._nest_step(1)
            else:
                e.restart_flag = 0
                self._goto("swap_ready")
            return
        if st == "swap_ready":
            self.texts.extend([(16, 10, f"PLAYER {self.active+1}", "cyan"), (18, 10, "READY", "cyan")])
            if self.t == 1:
                e.place_fighter()
                e.tmrs[2] = min(120, e.tmrs[2] + 30)
            e.frame_tick()
            if self.t >= 90:
                e.fighter_ready()
                self._goto("playing")
            return
        if st in ("player1", "handoff"):
            self.texts.append((18,11,f"PLAYER {self.active+1}","cyan"))
            if self.t >= 150:
                if st == "player1":
                    e.new_stage()
                    self._goto("stage_intro")
                else:
                    e.restart_flag = 0
                    self._goto("ready")
            return
        if st == "stage_intro":
            if e.p["not_chllg"] == 0:
                self.texts.append((18, 5, "CHALLENGING STAGE", "cyan"))
            else:
                self.texts.append((18, 10, "STAGE %d" % e.p["stgctr"], "cyan"))
            if self.t == 1 and e.sposn[FIGHTER] == 0:
                e.place_fighter()
            e.frame_tick()
            if self.t >= 100:
                e.fighter_ready()
                self._goto("playing")
            return
        if e.captured_text:
            self.texts.append((19, 6, "FIGHTER CAPTURED", "red"))
        if st == "playing":
            e.frame_tick()
            e.supv_score()
            if e.task0[0x08] == 0 and e.actv_nbr == 0:
                e.tmrs[3] = 4
                e.fx[0x00] = 0           # stop the formation pulse
                self._goto("clear")
            elif e.restart_flag:
                e.p["atk_wv_enbl"] = 0
                e.tmrs[3] = 4
                self._goto("dead")
            return
        if st == "clear":
            e.frame_tick()
            e.supv_score()
            if e.tmrs[3] == 0 and self.t > 60:
                if e.p["not_chllg"] == 0:
                    self._goto("chllg_result")
                else:
                    e.new_stage()
                    self._goto("stage_intro")
            return
        if st == "chllg_result":
            # gctl_chllng_stg_end: each step is c_tdelay_3 (~1.5 s) apart
            D = 90
            e.frame_tick()
            hits = e.flyng_hits_round
            t = self.t
            if t == 1:
                e.fx[0x14 if hits == 40 else 0x0E] = 1
            if t >= D:
                self.texts.append((18, 5, "NUMBER OF HITS", "cyan"))
            if t >= 2 * D:
                self.texts.append((18, 21, str(hits), "white"))
            if hits != 40:
                if t >= 3 * D:
                    self.texts.append((21, 8, "BONUS", "cyan"))
                if t >= 4 * D:
                    self.texts.append((21, 15, str(hits * 100), "white"))
                    if t == 4 * D:
                        e.collsn[0x0F] += hits          # x100 via the score table
                        e.supv_score()
                end = 6 * D
            else:
                blink_end = 3 * D + 7 * 16
                if 3 * D <= t < blink_end and ((t - 3 * D) // 16) % 2 == 0:
                    self.texts.append((15, 10, "PERFECT !", "red"))
                if t >= blink_end:
                    self.texts.append((21, 2, "SPECIAL BONUS 10000 PTS", "yellow"))
                    if t == blink_end:
                        e.collsn[0x0F] += 100
                        e.supv_score()
                end = blink_end + 2 * D
            if t >= end:
                e.new_stage()
                self._goto("stage_intro")
            return
        if st == "dead":
            e.frame_tick()
            e.supv_score()
            if e.tmrs[3] == 0 and e.flying_nbr == 0 and self.t > 60:
                e.p["nships"] -= 1
                self.lives = e.p["nships"]
                if self.lives <= 0:
                    self._goto("gameover")
                elif len(self.players) == 2 and self.players[1-self.active].p["nships"] > 0 and e.restart_flag == 1:
                    self._begin_swap()
                else:
                    e.restart_flag = 0
                    self._goto("ready")
            return
        if st == "ready":
            self.texts.append((18, 10, "READY", "cyan"))
            e.frame_tick()
            if self.t == 1:
                e.place_fighter()
            if self.t >= 100:
                e.fighter_ready()
                # a cleared stage while dead goes straight to the next one
                if e.task0[0x08] == 0 and e.actv_nbr == 0:
                    e.new_stage()
                    self._goto("stage_intro")
                else:
                    self._goto("playing")
            return
        if st == "gameover":
            self.texts.append((18, 9, "GAME OVER", "cyan"))
            e.frame_tick()
            if self.t >= 240:
                e.fx[0x17] = 1           # silence (sound manager reset)
                self.hiscore = max(self.hiscore, e.hiscore)
                self._next_player()
            return
