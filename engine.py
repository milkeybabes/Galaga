"""
Galaga game logic, ported routine-by-routine from the Z80 disassembly
(https://github.com/hackbar/galaga). Routine names in comments match the
disassembly labels so each piece can be checked against the original.

The arcade keeps its state in shared RAM arrays indexed by "object" number
(0x00-0x7E, even = .b0, odd = .b1). This port keeps exactly the same layout
so the original algorithms can be followed byte-for-byte:

  obj     b_8800              object state / motion-queue slot (or counter)
  scode   ds_sprite_code      sprite code / colour
  sposn   ds_sprite_posn      sprite x / y<7:0>
  sctrl   ds_sprite_ctrl      flip+double bits / y<8>
  notif   b_9200              collision notification
  mq      ds_bug_motion_que   12 flight slots x 0x14 bytes

All tables (flight vectors, stage layouts, formation geometry, timers) are
stored as standalone Python data tables.

Object numbering:
  00-06 captured ships, 08-2E yellow (bees), 30-36 bosses, 38-3E transients,
  40-5E red (butterflies), 60/62 fighter, 64/66 rockets, 68-76 bombs.
"""
import random

from game_data import (A_HOME_RC, A_D_08CD, A_D_08EB, A_D_0909, A_FMTN_HPOS_ORIG,
                 A_WINGMEN, A_BOSS_SCODE, A_BREATH_BITMAPS, A_COMBAT_IDX,
                 A_CHALLG_IDX, A_COMBAT_DAT, A_CHALLG_DAT, A_ATTK_WAV_IDS,
                 A_CHLLG_ATTRIB, A_D_2908, A_D_290E, A_FLV_LUT, A_SPAWN_LUT,
                 A_BMBR_CFG_LUT, S_HOME_RC, S_FLV_00F1, S_FLV_ATK_YLLW,
                 S_FLV_ATK_RED, S_FLV_0411, S_FLV_ROGUE, S_FLV_BBEE,
                 S_FLV_CBOSS, S_FLV_CBOSS_HOME, A_BEAM_TILES, MAIN, FLIGHT)

INACTIVE = 0x80
FIGHTER = 0x62
FIGHTER2 = 0x60
ROCKET0, ROCKET1 = 0x64, 0x66
BOMB0 = 0x68
QSIZE = 0x14
NSLOTS = 12


def s8(v):
    v &= 0xFF
    return v - 256 if v & 0x80 else v


def div16(hl, a):
    """c_0EAA / c_divmod: HL = HL / A (restoring division, literal port)."""
    c = a & 0xFF
    acc = 0
    cy = 0
    hl &= 0xFFFF
    for _ in range(17):
        acc = (acc << 1) | cy
        cy = acc >> 8
        acc &= 0xFF
        if cy:
            acc = (acc - c) & 0xFF
            cy = 1
        else:
            if acc < c:
                cy = 0
            else:
                acc = (acc - c) & 0xFF
                cy = 1
        hl = (hl << 1) | cy
        cy = hl >> 16
        hl &= 0xFFFF
    return hl


def divmod8(hl, a):
    """c_divmod: returns (quotient HL, remainder A) for 8-bit divisor."""
    if a == 0:
        return 0xFFFF, 0
    return (hl // a) & 0xFFFF, hl % a


class Sound:
    """The shared b_9AA0 sound count/enable bytes read by the sound CPU."""
    def __init__(self):
        self.regs = bytearray(0x20)

    def fx(self, idx, val=1):
        self.regs[idx] = val & 0xFF


class Engine:
    def __init__(self, rank=3, seed=None):
        self.main = MAIN
        self.sub = FLIGHT
        self.rank = rank            # b_mchn_cfg_rank: 3 = factory default "A (easy)"
        self.rng = random.Random(seed)
        self.snd = Sound()
        self.fx = self.snd.regs
        self.mv_signage = 0          # ds_9200_glbls + 0x11 (read by the sound CPU)
        self.reset_game()

    # ------------------------------------------------------------------
    # memory helpers
    def m(self, a):
        return self.main[a]

    def s(self, a):
        return self.sub[a & 0x0FFF]

    def q(self, slot, off):
        return self.mq[slot + off]

    def qs(self, slot, off, v):
        self.mq[slot + off] = v & 0xFF

    # ------------------------------------------------------------------
    def reset_game(self):
        self.obj = bytearray([INACTIVE] * 0x80)
        for i in range(1, 0x80, 2):
            self.obj[i] = 0
        self.scode = bytearray(0x80)
        self.sposn = bytearray(0x80)
        self.sctrl = bytearray(0x80)
        self.notif = bytearray(0x80)
        self.mq = bytearray(QSIZE * NSLOTS)
        self.hpos_sp = bytearray(0x20)     # ds_hpos_spcoords
        self.hpos_t = bytearray(0x20)      # ds_hpos_loc_t (even offs, odd orig)
        self.bmp = bytearray(0x10)         # ds10_9920
        self.frame = [0, 0, 0]             # ds3_92A0_frame_cts
        self.tmrs = [0, 0, 0, 0]           # ds4_game_tmrs
        self.task0 = bytearray(0x20)       # ds_cpu0_task_actv
        self.task1 = bytearray(8)          # ds_cpu1_task_actv
        self.nsp = bytearray(0x0B)         # ds_new_stage_parms
        self.b92C0 = bytearray(0x10)       # bomber timers / bomb flags
        self.b92E2 = bytearray(2)
        self.b92A0 = bytearray(0x10)       # [3] dx flag [4,5] rocket attr [0A] cont. bombing
        self.b92B0 = bytearray(0x10)       # bomb x-rate
        self.boss_pool = bytearray([0xFF] * 12)
        self.X3 = bytearray(3)             # ds3_99B0_X3attackcfg
        self.nest_dir = 0                  # ds_9200_glbls + 0x0F
        self.enemy_enbl = 1                # ds_9200_glbls + 0x0B
        self.restart_flag = 0              # ds_9200_glbls + 0x13
        self.no_restart = 0                # ds_9200_glbls + 0x17
        self.flying_cnt = 0
        self.flying_nbr = 0
        self.actv_cnt = 0
        self.actv_nbr = 0
        self.collsn = [0] * 16             # ds_bug_collsn_hit_mult
        self.flying_hit_cnt = 0            # w_bug_flying_hit_cnt
        self.flyng_hits_round = 0
        self.atkwav = []                   # ds_8920
        self.atk_p = 0
        self.fire_pressed = False
        self.left = self.right = False
        # player state (ds_plyr_actv)
        self.p = dict(nships=3, stgctr=0, nestlr_inh=0, not_chllg=1, attkwv_ctr=0,
                      two_ship=0, cboss_obj=1, cboss_slot=0, captr_flag=0,
                      cboss_cflag=0, cboss_wingm=0, bbee_obj=0, bbee_clr_a=0,
                      bbee_clr_b=0, bbee_tmr=0, atk_wv_enbl=0, enmy_ct_actv=0,
                      hit_ct=0, shot_ct=0)
        self.bscode = bytearray([1, 0xB5] * 4)   # _ds_bmbr_boss_scode
        self.chllg_attrib = bytearray(2)
        self.score = 0
        self.hiscore = 20000
        self.next_bonus = 20000
        self.bonus_step = 70000
        self.capture_enabled = True
        self.cs = bytearray(5)          # ds5_928A_captr_status
        self.glbls_0D = 0               # boss connected with ship, fire disabled
        self.captured_text = False      # "FIGHTER CAPTURED" message
        self.clear_playfield()

    def clear_playfield(self):
        """c_sctrl_playfld_clr: tile RAM (0x8000) / colour RAM (0x8400)."""
        self.tiles = bytearray([0x24] * 0x400)
        self.tcolor = bytearray(0x400)

    # ==================================================================
    # stage setup
    # ==================================================================
    def c_2C00(self):
        """stg_bombr_setparms: per-stage bomber parameters."""
        a = self.p["stgctr"]
        while a >= 0x1B:
            a -= 4
        l = (a - 1) & 0xFF                       # dec a; ld l,a; rlca; rlca; add a,l
        r = ((l << 2) | (l >> 6)) & 0xFF
        e = (r + l) & 0xFF
        lut = A_BMBR_CFG_LUT + 2 * self.rank
        base = self.m(lut) | (self.m(lut + 1) << 8)
        hl = base + e
        for i in range(5):
            v = self.m(hl + i)
            self.nsp[i * 2] = v >> 4
            self.nsp[i * 2 + 1] = v & 0x0F
        st = self.p["stgctr"]
        if st < 3:
            self.nsp[0x0A] = 0
        elif ((st | 0xFC) + 1) & 0xFF == 0:
            self.nsp[0x0A] = 0
        else:
            self.nsp[0x0A] = 0x0A
        self.b92C0[0] = 0x16
        self.b92C0[1] = 0x02
        self.b92C0[2] = 0x02
        self.star_speed = (min(st, 0x10) << 2 & 0x70) + 0x40

    def c_12C3(self, offset=0):
        """gctl_stg_fmtn_hpos_init: formation home position tables."""
        for i in range(16):
            self.hpos_t[i * 2] = 0
            self.hpos_t[i * 2 + 1] = self.m(A_FMTN_HPOS_ORIG + i)
        for i in range(10):
            self.hpos_sp[i * 2] = self.m(A_FMTN_HPOS_ORIG + i)
            self.hpos_sp[i * 2 + 1] = 0
        for i in range(6):
            a = (self.m(A_FMTN_HPOS_ORIG + 10 + i) + offset) & 0xFF
            a = (~(a + 0x4F)) & 0xFF
            v = a << 1
            self.hpos_sp[20 + i * 2] = v & 0xFF
            self.hpos_sp[20 + i * 2 + 1] = v >> 8
        self.nest_dir = 0

    def c_2896(self):
        """stg_init_env: sprite codes/colours and bomb-drop bits per class."""
        bits_addr = A_D_2908
        if self.p["not_chllg"] == 0:
            st = self.p["stgctr"]
            a = ((st >> 2) | (st << 6)) & 0xFF   # rrca x2
            c = a
            a = ((a >> 1) | (a << 7)) & 0xFF
            b = a
            sel = 3 if (a & 0x1C) else (b & 3)
            self.chllg_attrib[0] = self.m(A_CHLLG_ATTRIB + sel * 2)
            self.chllg_attrib[1] = self.m(A_CHLLG_ATTRIB + sel * 2 + 1)
            d = self.m(A_D_290E + (c & 7))
            e = d
        else:
            d = (0x18 + 3) * 2
            e = (0x10 + 2) * 2
        state = {"ixl": 1, "c": 0, "iy": bits_addr}

        def cls(start, count, ixh):
            l = start
            for _ in range(count):
                state["ixl"] -= 1
                if state["ixl"] == 0:
                    state["c"] = self.m(state["iy"])
                    state["iy"] += 1
                    state["ixl"] = 8
                c = state["c"]
                cy = c >> 7
                state["c"] = ((c << 1) | cy) & 0xFF
                self.scode[l] = ((ixh >> 1) | (cy << 7)) & 0xFF
                l += 2
        cls(0x08, 20, d)
        cls(0x30, 8, (0x08 + 0) * 2)
        cls(0x40, 16, e)

    def c_25A2(self):
        """gctl_stg_new_atk_wavs_init: build the attack wave table (ds_8920)."""
        ids_p = A_ATTK_WAV_IDS
        c = self.p["stgctr"]
        a = c
        while a >= 0x17:
            a -= 4
        b = a
        if (a + 1) & 3:
            idx_row = A_COMBAT_IDX + self.rank * 17
            off = (b - (b >> 2) - 1) & 0xFF          # 8-bit: stage 0 reads index 0xFF
            row_off = self.m(idx_row + off)
            hl = A_COMBAT_DAT + row_off
        else:
            off = (c >> 2) & 7
            row_off = self.m(A_CHALLG_IDX + off)
            hl = A_CHALLG_DAT + row_off
        self.b92E2[0] = self.m(hl)
        self.b92E2[1] = self.m(hl + 1)
        hl += 2
        tbl = [0x7E]
        while True:
            a = self.m(hl)
            hl += 1
            if a == 0xFF:
                break
            ctrl0 = a
            tmp = [0xFF] * 16
            if ctrl0 & 0x0F:
                cnt = ctrl0 & 0x0F
                cc = ctrl0
                e = (cnt >> 1) + 4
                for bb in range(cnt, 0, -1):
                    while True:
                        r = self.rng.randrange(256)
                        q, rem = divmod8(r, e)
                        if bb & 1:
                            rem |= 8
                        if tmp[rem] == 0xFF:
                            break
                    v = (bb << 1) & 0xFF
                    cy = cc >> 7
                    cc = ((cc << 1) | cy) & 0xFF
                    if cy:
                        v |= 0x40
                    tmp[rem] = v | 0x38
            # insert the 8 non-transient object IDs
            k = 0
            for bb in range(8, 0, -1):
                while tmp[k] != 0xFF:
                    k += 1
                tmp[k] = self.m(ids_p)
                ids_p += 1
                k += 1
                if bb == 5:
                    k = 8
            b_ctl = self.m(hl)
            c_ctl = self.m(hl + 1)
            hl += 2
            k = 0
            while tmp[k] != 0xFF:
                tbl += [b_ctl, tmp[k], c_ctl, tmp[k + 8]]
                k += 1
            tbl.append(0x7E)
        p = self.p
        if p["cboss_cflag"] and not p["two_ship"] and p["not_chllg"]:
            # l_2681: captured ship (object 4) flies in with the last pair
            tbl[-1] = tbl[-5]
            tbl.append(0x04)
            tbl.append(0x7F)
            self.scode[0x04] = 0x80 + 0x07
        else:
            tbl[-1] = 0x7F
        self.atkwav = tbl
        self.atk_p = 0

    def new_stage(self):
        """Stage setup sequence (stg_init_splash and friends)."""
        p = self.p
        p["stgctr"] = (p["stgctr"] + 1) & 0xFF   # 8-bit counter, as on the arcade
        if p["stgctr"] == 0:
            p["stgctr"] = 1    # arcade breaks at "stage 0"; this port loops back to stage 1
        p["not_chllg"] = (p["stgctr"] + 1) & 3
        p["attkwv_ctr"] = 0
        p["nestlr_inh"] = 0
        p["atk_wv_enbl"] = 0
        p["bbee_obj"] = 0
        p["bbee_tmr"] = 0
        p["cboss_obj"] = 1
        self.flying_hit_cnt = 0
        self.flyng_hits_round = 0
        self.bscode = bytearray([1, 0xB5] * 4)
        for i in range(0, 0x60, 2):
            self.obj[i] = INACTIVE
            self.obj[i + 1] = 0
            self.sposn[i] = self.sposn[i + 1] = 0
            self.sctrl[i] = self.sctrl[i + 1] = 0
            self.notif[i] = self.notif[i + 1] = 0
        self.mq = bytearray(QSIZE * NSLOTS)
        self.boss_pool = bytearray([0xFF] * 12)
        self.c_2C00()
        self.c_12C3(0)
        self.c_2896()
        self.c_25A2()
        self.task0[0x08] = 1   # f_2916 attack waves
        self.task0[0x0A] = 1   # f_2A90 nest left/right
        self.task0[0x09] = 0   # f_1DE6 breathing
        self.task0[0x10] = 0   # f_1B65 bombers
        self.task0[0x04] = 0   # f_1A80 bonus bee
        for t in (0x11, 0x18, 0x19, 0x1C, 0x1D):
            self.task0[t] = 0
        self.cs = bytearray(5)
        self.captured_text = False
        self.clear_playfield()
        self.tmrs[2] = 120

    def game_or_demo_init(self):
        """c_game_or_demo_init: rocket and bomb sprite codes."""
        c, d = 0, 0x09
        for k in range(10):
            l = 0x64 + 2 * k
            self.scode[l] = 0x30
            self.sposn[l] = 0
            self.sctrl[l] = c
            self.scode[l + 1] = d
            if k == 1:
                c, d = 1, 0x0B
        for k in range(8):
            self.obj[BOMB0 + 2 * k] = INACTIVE
        self.obj[ROCKET0] = self.obj[ROCKET1] = INACTIVE

    def place_fighter(self):
        """c_player_respawn: put the ship on screen."""
        self.scode[FIGHTER] = 6
        self.scode[FIGHTER + 1] = 9
        self.sposn[FIGHTER] = 0x7A
        self.sposn[FIGHTER + 1] = 0x29
        self.sctrl[FIGHTER + 1] = 1
        self.sctrl[FIGHTER] = 0
        self.obj[FIGHTER] = INACTIVE
        self.task0[0x14] = 1      # f_1F85 ship movement
        self.b92A0[3] = 0

    def fighter_ready(self):
        """plyr_respawn_rdy"""
        self.task0[0x15] = 1      # f_1F04 fire
        self.task1[5] = 1         # f_05EE fighter collisions
        self.p["atk_wv_enbl"] = 1
        self.restart_flag = 0

    # ==================================================================
    # per-frame update
    # ==================================================================
    def frame_tick(self):
        """Run one 60Hz frame: sub-CPU IRQ timers, main CPU tasks, sub CPU tasks."""
        # jp_0513_rst38: frame counters
        f0 = (self.frame[0] + 1) & 0xFF
        self.frame[0] = f0
        l, h = self.frame[1], self.frame[2]
        t = f0 & 0x1F
        if t == 1:
            h = (h + 1) & 0xFF
        elif t == 0:
            h |= 1
            l = (l + 1) & 0xFF
            h = (h + 1) & 0xFF
        self.frame[1], self.frame[2] = l, h
        cont = 1 if (self.actv_nbr < self.nsp[7]) else 0
        self.b92A0[0x0A] = cont & self.task0[0x15] & 1

        # main CPU tasks in d_cpu0_task_table order
        if self.task0[0x04]:
            self.f_1A80()
        self.f_0857()
        if self.task0[0x08]:
            self.f_2916()
        if self.task0[0x09]:
            self.f_1DE6()
        if self.task0[0x0A]:
            self.f_2A90()
        self.f_1DB3()
        self.f_23DD(self.frame[0])
        self.f_1EA4()
        if self.task0[0x10]:
            self.f_1B65()
        if self.task0[0x11]:
            self.f_19B2()
        if self.task0[0x14]:
            self.f_1F85()
        if self.task0[0x15]:
            self.f_1F04()
        self.f_1DD2()
        if self.task0[0x18]:
            self.f_2222()
        if self.task0[0x19]:
            self.f_21CB()
        if self.task0[0x1C]:
            self.f_20F2()
        if self.task0[0x1D]:
            self.f_2000()

        # sub CPU tasks
        self.f_08D3()
        self.f_06F5()
        if self.task1[5]:
            self.f_05EE()
        self.fire_pressed = False

    # ------------------------------------------------------------------
    def f_1DD2(self):
        """Decrement the 4 game timers (frame_cts[2] is even 1 frame in 32)."""
        if self.frame[2] & 1:
            return
        for i in range(4):
            if self.tmrs[i]:
                self.tmrs[i] -= 1

    def f_0857(self):
        """Bomber timers / bomb enables based on stage parameters."""
        b = self.tmrs[2]
        if b < 0x3C:
            self.nsp[4] = self.nsp[5]
        c = self.actv_nbr
        self.b92C0[8] = self.c_08BE(self.nsp[0], A_D_0909, c)
        if self.b92A0[0x0A]:
            self.b92C0[4] = self.b92C0[5] = self.b92C0[6] = 2
            self.fx[0x00] = 0
            return
        self.b92C0[4] = self.c_08BE(self.nsp[1], A_D_0909 + 32, c)
        self.b92C0[5] = self.c_08AD(self.nsp[2], A_D_08CD, b)
        self.b92C0[6] = self.c_08AD(self.nsp[3], A_D_08EB, b)

    def c_08AD(self, a, hl, b):
        hl += a * 3
        if b < 0x28:
            hl += 1
        if b == 0:
            hl += 1
        return self.m(hl)

    def c_08BE(self, a, hl, c):
        hl += 2 * a
        q = (c << 8) // 10 >> 8
        return self.m(hl + q)

    # ------------------------------------------------------------------
    def f_2916(self):
        """Launch attack-wave creatures into the motion queue."""
        p = self.p
        tok = self.atkwav[self.atk_p]
        if tok == 0x7F:
            if self.flying_nbr:
                return
            self.task0[0x08] = 0
            self.task0[0x04] = 1
            self.task0[0x10] = 1
            p["nestlr_inh"] = 1
            return
        if tok == 0x7E:
            if not p["atk_wv_enbl"]:
                return
            if self.flying_nbr:
                self.tmrs[0] = 2
                return
            if p["not_chllg"] == 0:
                if self.tmrs[0] == 1:
                    self.flying_hit_cnt = 8
                    return
                if self.tmrs[0]:
                    return
            self.atk_p += 1
            p["attkwv_ctr"] += 1
            return
        c = tok
        if not (c & 0x80):
            if self.frame[0] & 7:
                return
        c = (c << 1) & 0xFF
        slot = None
        for n in range(NSLOTS):
            if not (self.mq[n * QSIZE + 0x13] & 1):
                slot = n * QSIZE
                break
        if slot is None:
            return
        a = self.atkwav[self.atk_p + 1]
        b = a
        if (a & 0x78) == 0x78:
            a &= ~0x40
        self.atk_p += 2
        if a >= 0x60:
            return      # garbage ID (only possible on the stage-0 wrap): no RAM to scribble on here
        self.qs(slot, 0x10, a)
        L = a
        self.obj[L] = 7
        self.obj[L + 1] = slot
        if (a & 0x38) == 0x38:
            # transients
            if b & 0x40:
                e, d = 0x10, 0x02
            elif p["attkwv_ctr"] == 2:
                e, d = 0x08, 0x00
            else:
                e, d = 0x18, 0x03
            self.scode[L + 1] = d
            self.scode[L] = e
            self.qs(slot, 0x0F, 0)
        else:
            d = self.scode[L]
            self.scode[L] = d & 0x78
            self.scode[L + 1] = d & 0x07
            self.qs(slot, 0x0F, self.b92E2[1] if (d & 0x80) else 0)
        d = c
        c &= 0x7F
        self.qs(slot, 0x0E, 0x44 if (c & 0x02) else 0x08)
        lo = self.m(A_FLV_LUT + c)
        hi = self.m(A_FLV_LUT + c + 1)
        self.qs(slot, 0x08, lo)
        self.qs(slot, 0x09, hi & 0x1F)
        sel = (hi >> 4) & 0x0E
        sp = A_SPAWN_LUT + sel * 3
        if d & 0x80:
            sp += 3
        self.qs(slot, 0x01, self.m(sp))
        self.qs(slot, 0x03, self.m(sp + 1))
        self.qs(slot, 0x05, self.m(sp + 2))
        self.qs(slot, 0x00, 0)
        self.qs(slot, 0x02, 0)
        self.qs(slot, 0x04, 0)
        self.qs(slot, 0x0D, 1)
        self.qs(slot, 0x13, (1 | d) & 0x81)

    # ------------------------------------------------------------------
    def f_2A90(self):
        """Nest left/right drift while the attack waves come in."""
        if ((self.frame[0] - 1) & 3) != 0:
            return
        if self.actv_nbr == 0 and self.task0[0x08] == 0:
            self.task0[0x0A] = 0
            return
        c = 1 if self.nest_dir == 0 else -1
        for i in range(0, 20, 2):
            self.hpos_t[i] = (self.hpos_t[i] + c) & 0xFF
            self.hpos_sp[i] = (self.hpos_sp[i] + c) & 0xFF
        a = self.hpos_t[0]
        if self.p["nestlr_inh"] and a == 0:
            self.nest_dir = 0
            self.task0[0x0A] = 0
            self.task0[0x09] = 1
            self.snd.fx(0x00)
            return
        if a == 32:
            self.nest_dir = 1
        elif a == 0xE0:
            self.nest_dir = 0

    def f_1DE6(self):
        """Pulsating expand/contract of the collective."""
        if self.frame[0] & 3:
            return
        e = self.nest_dir
        if e & 0x80:
            d = -1
            self.nest_dir = (self.nest_dir - 1) & 0xFF
        else:
            d = 1
            self.nest_dir = (self.nest_dir + 1) & 0xFF
        if e == 0x1F:
            self.nest_dir |= 0x80
        if e == 0x81:
            self.nest_dir &= 0x7F
        c = self.nest_dir
        self.mv_signage = d & 0xFF
        if (e & 7) == 0:
            row = (c & 0x18) * 2
            for i in range(16):
                self.bmp[i] = self.m(A_BREATH_BITMAPS + row + i)
        if (e >> 7) & 1:
            b1, b2 = 1, -1
        else:
            b1, b2 = -1, 1
        self._c_1E43(0, 5, b1)
        self._c_1E43(5, 11, b2)

    def _c_1E43(self, start, count, b):
        for k in range(start, start + count):
            v = self.bmp[k]
            cy = v & 1
            self.bmp[k] = ((v >> 1) | (cy << 7)) & 0xFF
            if not cy:
                continue
            e = k * 2
            self.hpos_t[e] = (self.hpos_t[e] + b) & 0xFF
            lo = self.hpos_sp[e]
            nv = lo + b
            self.hpos_sp[e] = nv & 0xFF
            if nv > 0xFF or nv < 0:
                self.hpos_sp[e + 1] ^= 1

    # ------------------------------------------------------------------
    def f_1DB3(self):
        for l in range(0, 0x60, 2):
            if self.notif[l] & 0x80:
                self.notif[l] &= 0x7F
                self.obj[l] = 4
                self.obj[l + 1] = 0x40
                self.scode[l + 1] = 0x0A  # f_1DB3: colour byte, not sprite tile

    def f_23DD(self, a):
        """Object status updater (c_23E0)."""
        if not (a & 1):
            if a & 2:
                self.actv_nbr = self.actv_cnt
                self.actv_cnt = 0
            return
        e = a & 2
        cnt = self.actv_cnt
        for _ in range(32):
            st = self.obj[e]
            inc = False
            if not (st & 0x80):
                if st == 1:
                    # resting: flap wings with the 4Hz timer
                    v = self.scode[e]
                    v = ((v >> 1) | ((v & 1) << 7)) & 0xFF
                    bit = (self.frame[2] >> 1) & 1
                    self.scode[e] = ((v << 1) | bit) & 0xFF
                    if self.enemy_enbl:
                        self._place_home(e)
                    inc = True
                elif st == 2:
                    if self.sctrl[e] & 1:
                        if self.scode[e] & 7:
                            self.scode[e] -= 1
                        else:
                            self.sctrl[e] &= ~1
                    else:
                        if (self.scode[e] & 7) == 6:
                            self.obj[e] = 1
                        else:
                            self.scode[e] += 1
                    self._place_home(e)
                    inc = True
                elif st == 9:
                    r = self.home_rc(e)
                    col = self.home_rc(e + 1)
                    slot = self.obj[e + 1]
                    if slot + 0x12 < len(self.mq):
                        self.mq[slot + 0x11] = self.hpos_t[col]
                        self.mq[slot + 0x12] = self.hpos_t[r]
                    inc = True
                elif st == 8:
                    cn = (self.obj[e + 1] - 1) & 0xFF
                    if cn == 0:
                        self.sposn[e] = 0
                        self.sctrl[e] = 0
                        self.obj[e] = INACTIVE
                    else:
                        self.obj[e + 1] = cn
                        if (cn & 3) == 0:
                            self.scode[e] = (self.scode[e] + 4) & 0xFF
                elif st == 4:
                    inc = self._explode(e)
                elif st == 5:
                    self.obj[e + 1] = (self.obj[e + 1] - 1) & 0xFF
                    if self.obj[e + 1] == 0:
                        self.obj[e] = INACTIVE
                        self.sposn[e] = 0
                        self.sctrl[e] = 0
                elif st in (3, 6):
                    inc = self._bounds(e, st)
                elif st == 7:
                    self.obj[e] = 3
                    inc = True
            if inc:
                cnt += 1
            e += 4
        self.actv_cnt = cnt

    def home_rc(self, idx):
        return self.m(A_HOME_RC + idx)

    def _place_home(self, e):
        r = self.home_rc(e)
        col = self.home_rc(e + 1)
        self.sposn[e] = self.hpos_sp[col]
        self.sposn[e + 1] = self.hpos_sp[r]
        self.sctrl[e + 1] = self.hpos_sp[r + 1]

    def _explode(self, e):
        a = self.obj[e + 1]
        if a == 0x45:
            n = self.notif[e]
            if n == 0x01:
                self.sposn[e] = 0
                self.sctrl[e] = 0
                self.obj[e] = INACTIVE
                return False
            # show score bitmap
            self.scode[e] = n
            if n >= 0x37:
                c = 0x0D if n < 0x3A else 0x0E
                self.scode[e + 1] = c
            c = 8
            if n < 0x3B:
                c = 0
                self.sposn[e] = (self.sposn[e] + 8) & 0xFF
            ny = self.sposn[e + 1] + 8
            self.sposn[e + 1] = ny & 0xFF
            if ny > 0xFF:
                self.sctrl[e + 1] ^= 1
            self.sctrl[e] = c
            self.obj[e] = 5
            self.obj[e + 1] = 0x13
            return False
        a += 1
        self.obj[e + 1] = a
        if a == 0x45:
            a += 3
        if a == 0x44:
            self.sposn[e] = (self.sposn[e] - 8) & 0xFF
            y = self.sposn[e + 1] - 8
            self.sposn[e + 1] = y & 0xFF
            if y < 0:
                self.sctrl[e + 1] ^= 1
            self.sctrl[e] = 0x0C
        self.scode[e] = a
        return False

    def _bounds(self, e, st):
        x = self.sposn[e]
        out = x >= 0xF4
        if not out:
            y = ((self.sctrl[e + 1] & 1) << 7) | (self.sposn[e + 1] >> 1)
            out = y < 0x0B or y >= 0xA5
        if not out:
            return st != 6
        if st == 3:
            slot = self.obj[e + 1]
            if slot + 0x13 < len(self.mq):
                self.mq[slot + 0x13] = 0
        self.obj[e] = INACTIVE
        self.sposn[e] = 0
        return False

    # ------------------------------------------------------------------
    def f_1EA4(self):
        """Bomb position updater."""
        dy = (self.frame[0] & 1) + 2
        for k in range(8):
            l = BOMB0 + 2 * k
            if self.scode[l] != 0x30 or self.sposn[l] == 0:
                continue
            r = self.b92B0[2 * k]
            a = (r & 0x7E) + self.b92B0[2 * k + 1]
            self.b92B0[2 * k + 1] = a & 0x1F
            dx = (a >> 5) & 7
            if r & 0x80:
                dx = -dx
            self.sposn[l] = (self.sposn[l] + dx) & 0xFF
            y = self.sposn[l + 1] + dy
            self.sposn[l + 1] = y & 0xFF
            if y > 0xFF:
                self.sctrl[l + 1] ^= 1

    # ------------------------------------------------------------------
    def f_1F85(self):
        """Ship movement (c_1F92)."""
        if self.left == self.right:
            self.b92A0[3] = 0
            return
        self.b92A0[3] ^= 1
        dx = 1 if self.b92A0[3] else 2
        x = self.sposn[FIGHTER]
        if x == 0:
            return
        if self.right:
            if x >= 0xD1 and self.p["two_ship"] & 1:
                return
            if x >= 0xE1:
                return
            x += dx
        else:
            if x < 0x12:
                return
            x -= dx
        self.sposn[FIGHTER] = x & 0xFF
        if self.p["two_ship"] & 1:
            self.sposn[FIGHTER2] = (x + 0x0F) & 0xFF

    def f_1F04(self):
        """Fire button -> launch rocket (c_1F0F)."""
        if not self.fire_pressed:
            return
        if self.sposn[ROCKET0] == 0:
            r, k = ROCKET0, 4
        elif self.sposn[ROCKET1] == 0:
            r, k = ROCKET1, 5
        else:
            return
        if self.sctrl[FIGHTER + 1] & 4:
            return
        if self.sposn[FIGHTER] == 0:
            return
        self.sctrl[r + 1] = self.sctrl[FIGHTER + 1]
        self.sposn[r] = self.sposn[FIGHTER]
        self.sposn[r + 1] = self.sposn[FIGHTER + 1]
        b = self.sctrl[FIGHTER]
        self.sctrl[r] = ((self.p["two_ship"] & 1) << 3) | b
        a = self.scode[FIGHTER] & 7
        if a >= 5:
            code = 0x30
        elif a >= 2:
            code = 0x31
        else:
            code = 0x33
        self.scode[r] = code
        if a >= 4:
            a = ((~a) + 0x47) & 0xFF
        cc = (a << 1) & 0xFF
        bb = ((b >> 3) | (b << 5)) & 0x60
        bb ^= 0x60
        self.b92A0[k] = bb | cc
        self.obj[r] = 6
        self.snd.fx(0x0F)
        self.p["shot_ct"] += 1

    # ------------------------------------------------------------------
    def f_1A80(self):
        """Bonus-bee manager."""
        p = self.p
        if self.actv_nbr >= self.nsp[0x0A]:
            return
        if p["bbee_tmr"] == 0:
            found = None
            for l in list(range(0x08, 0x30, 2)) + list(range(0x40, 0x60, 2)):
                if self.obj[l] == 1:
                    found = l
                    break
            if found is None:
                return
            p["bbee_tmr"] = 0xC0
            c = self.scode[found + 1]
            q, a = divmod8(p["stgctr"] >> 2, 3)
            a += 4
            p["bbee_obj"] = found
            p["bbee_clr_a"] = c
            p["bbee_clr_b"] = a
            self.snd.fx(0x12, a)
            return
        a = (p["bbee_tmr"] + 1) & 0xFF
        if a != 0:
            p["bbee_tmr"] = a
            e = p["bbee_obj"]
            if self.obj[e] != 1:
                self.task0[0x04] = 0
                return
            self.scode[e + 1] = p["bbee_clr_b"] if (a & 0x10) else p["bbee_clr_a"]
            return
        if not self.task0[0x15]:
            p["bbee_tmr"] = 0xE0
            return
        e = p["bbee_obj"]
        if self.obj[e] == 1 and not (self.notif[e] & 0x80):
            i = p["bbee_clr_b"] - 4
            self.X3[0] = 3
            # d_1B59 parameters
            tbl = (0x1E, 0xBD, 0x0A, 0xB8, 0x14, 0xBC)
            self.X3[1] = tbl[i * 2]
            self.X3[2] = tbl[i * 2 + 1]
            ptr = S_FLV_BBEE[i & 0x0F]
            c = self.scode[e]
            self.scode[e] = ((i << 3) + 0x56) & 0xFF
            p["bbee_clr_a"] = (c & 0xF8) | (p["bbee_clr_a"] & 7)
            self.c_1083(e, ptr)
        self.task0[0x04] = 0

    # ------------------------------------------------------------------
    def f_1B65(self):
        """Manage bomber attacks."""
        if self.enemy_enbl:
            if not (self.task0[0x15] and not self.task0[0x1D]):
                return
        for n in range(4):
            if self.boss_pool[n * 3] != 0xFF:
                a = self.boss_pool[n * 3]
                self.boss_pool[n * 3] = 0xFF
                e = a & 0x7F
                if self.obj[e] != 1:
                    return
                ptr = self.boss_pool[n * 3 + 1] | (self.boss_pool[n * 3 + 2] << 8)
                self.c_1079(a, ptr)
                self.snd.fx(0x13)
                return
        if self.frame[0] & 0x0F:
            return
        for b in (3, 2, 1):
            k = 3 - b
            self.b92C0[k] = (self.b92C0[k] - 1) & 0xFF
            if self.b92C0[k] == 0:
                break
        else:
            return
        if self.flying_nbr >= self.nsp[4]:
            self.b92C0[k] = (self.b92C0[k] + 1) & 0xFF
            return
        self.b92C0[k] = self.b92C0[k + 4]
        sel = b - 1
        if sel == 0:
            self._launch_bee(0x08, 20, S_FLV_ATK_YLLW)
        elif sel == 1:
            self._launch_bee(0x40, 16, S_FLV_ATK_RED)
        else:
            self._launch_boss()

    def _launch_bee(self, start, count, ptr):
        bb = self.p["bbee_obj"]
        for k in range(count):
            l = start + 2 * k
            if self.obj[l] == 1 and l != bb:
                self.snd.fx(0x13)
                self.c_1083(l, ptr)
                return

    def _launch_boss(self):
        p = self.p
        # case_bmbr_boss: every other boss sortie is a capture-mode boss
        if self.capture_enabled and not p["cboss_cflag"]:
            p["cboss_wingm"] = (p["cboss_wingm"] + 1) & 0xFF
            if not (p["cboss_wingm"] & 1):
                for e in (0x30, 0x32, 0x34, 0x36):
                    if self.obj[e] == 1:
                        p["cboss_cflag"] = 1
                        p["cboss_obj"] = e
                        self._boss_setup(e, 2, 0, 0, S_FLV_CBOSS)
                        return
                return
        # escort selection (l_1C30)
        c = 0
        for i in range(6):
            e = self.m(A_WINGMEN + i)
            if p["bbee_obj"] == e:
                cy = 0
            else:
                cy = 1 if self.obj[e] == 1 else 0
            c = ((c << 1) | cy) & 0xFF
        saved = c
        # pass 1: two escorts
        for b in (4, 3, 2, 1):
            a = c & 7
            if a != 4 and a >= 3:
                if self._boss_activate(b, c, 0):
                    return
            c = ((c >> 1) | ((c & 1) << 7)) & 0xFF
        # pass 2: one escort
        c = saved
        for b in (4, 3, 2, 1):
            if c & 7:
                if self._boss_activate(b, c, 1):
                    return
            c = ((c >> 1) | ((c & 1) << 7)) & 0xFF
        # pass 3: any boss
        for e in (0x30, 0x32, 0x34, 0x36):
            if self.obj[e] == 1:
                self._boss_setup(e, 2, 0, 0)
                return
        # last pass: a captured (rogue) fighter dives on its own (l_1C83)
        for k in (0, 2, 4, 6):
            if self.obj[k] == 1:
                self.c_1083(k, S_FLV_ROGUE)
                return

    def _boss_activate(self, b, c, ixl):
        """c_1C8D"""
        a = b
        if a & 2:
            a ^= 1
        e = 0x30 + ((a & 3) << 1)
        if self.obj[e] != 1:
            return False
        self._boss_setup(e, ixl, b, c)
        return True

    def _boss_setup(self, e, ixl, b, c, ptr=None):
        """j_1CAE: boss dive with up to two escorts (and its captured ship)."""
        if ptr is None:
            ptr = S_FLV_0411 if self.enemy_enbl else S_FLV_00F1
        neg = 0x80 if (e & 2) else 0
        self.boss_pool[0] = e | neg
        self.boss_pool[1] = ptr & 0xFF
        self.boss_pool[2] = ptr >> 8
        b += 1
        k = (e & 7)
        self.bscode[k] = self.m(A_BOSS_SCODE + ixl * 2)
        self.bscode[k + 1] = self.m(A_BOSS_SCODE + ixl * 2 + 1)
        de = 3
        if ixl != 2:
            state = [b, c]
            if ixl == 0:
                de = self._c_1D03(state, de, neg, ptr)
            de = self._c_1D03(state, de, neg, ptr)
        # l_1CE3: a captured ship above this boss rides along
        k = self.boss_pool[0] & 0x07
        if self.obj[k] == 1:
            for n in (3, 6, 9):
                if self.boss_pool[n] == 0xFF:
                    self.boss_pool[n] = k | neg
                    self.boss_pool[n + 1] = ptr & 0xFF
                    self.boss_pool[n + 2] = ptr >> 8
                    break

    def _c_1D03(self, state, de, neg, ptr):
        b, c = state
        cy = c & 1
        c = ((c >> 1) | (cy << 7)) & 0xFF
        if not cy:
            b -= 1
            cy = c & 1
            c = ((c >> 1) | (cy << 7)) & 0xFF
            if not cy:
                b -= 1
        a = b
        b -= 1
        idx = self.m(A_WINGMEN + a)
        self.boss_pool[de] = (idx & 0x7F) | neg
        self.boss_pool[de + 1] = ptr & 0xFF
        self.boss_pool[de + 2] = ptr >> 8
        state[0], state[1] = b, c
        return de + 3

    def c_1079(self, l, ptr):
        flags = (l & 0x80) | 1
        self._j_108A(l & 0x7F, ptr, flags)

    def c_1083(self, l, ptr):
        flags = (((l >> 2) | (l << 6)) & 0x80) | 1
        self._j_108A(l, ptr, flags)

    def _j_108A(self, l, ptr, flags):
        slot = None
        for n in range(NSLOTS):
            if not (self.mq[n * QSIZE + 0x13] & 1):
                slot = n * QSIZE
                break
        if slot is None:
            return
        self.qs(slot, 0x08, ptr & 0xFF)
        self.qs(slot, 0x09, ptr >> 8)
        self.qs(slot, 0x0D, 1)
        self.qs(slot, 0x04, 0x00)
        self.qs(slot, 0x05, 0x01)
        self.qs(slot, 0x10, l)
        self.obj[l] = 9
        self.obj[l + 1] = slot
        x = self.sposn[l]
        y9 = self.sposn[l + 1] | ((self.sctrl[l + 1] & 1) << 8)
        # not flipped: 0x160 - y
        b = y9 >> 1
        cy0 = y9 & 1
        b = (-(b + ((-0x160 >> 1) & 0xFF))) & 0xFF
        cy0 ^= 1
        self.qs(slot, 0x01, b)
        self.qs(slot, 0x00, 0x80 if cy0 else 0)
        self.qs(slot, 0x03, x >> 1)
        self.qs(slot, 0x02, 0x80 if (x & 1) else 0)
        self.qs(slot, 0x13, flags)
        self.qs(slot, 0x0E, 0x1E)
        self.qs(slot, 0x0F, self.b92C0[8] if self.enemy_enbl else 0)

    # ==================================================================
    # sub CPU
    # ==================================================================
    def f_08D3(self):
        """Bug motion runner - the flight-path interpreter."""
        self.flying_nbr = self.flying_cnt
        self.flying_cnt = 0
        for n in range(NSLOTS):
            ix = n * QSIZE
            if not (self.mq[ix + 0x13] & 1):
                continue
            self.flying_cnt += 1
            L = self.mq[ix + 0x10]
            st = self.obj[L]
            if st not in (3, 7, 9):
                self._make_inactive(ix)
                continue
            self._mctl(ix)

    def _make_inactive(self, ix):
        L = self.mq[ix + 0x10]
        self.obj[L] = INACTIVE
        self.sposn[L] = 0
        self.mq[ix + 0x13] = 0

    def _home_ptr(self, ix):
        L = self.mq[ix + 0x10]
        return L

    def _mctl(self, ix):
        mq = self.mq
        mq[ix + 0x0D] = (mq[ix + 0x0D] - 1) & 0xFF
        if mq[ix + 0x0D] == 0:
            hl = mq[ix + 0x08] | (mq[ix + 0x09] << 8)
            r = self._load_tokens(ix, hl)
            if r is None:
                return  # "next pool idx" without positional update
        self._flite_cont(ix)

    def _save_ptr(self, ix, hl):
        self.mq[ix + 0x08] = hl & 0xFF
        self.mq[ix + 0x09] = (hl >> 8) & 0xFF

    def _finalize_skip(self, ix, hl):
        """l_0B8C: save ptr, .0D += 1, skip to next slot."""
        self._save_ptr(ix, hl)
        self.mq[ix + 0x0D] = (self.mq[ix + 0x0D] + 1) & 0xFF
        return None

    def _load_tokens(self, ix, hl):
        mq = self.mq
        s = self.s
        for _guard in range(64):
            a = s(hl)
            if a < 0xEF:
                # l_0BDC_flite_pth_load
                mq[ix + 0x0A] = a & 0x0F
                mq[ix + 0x0B] = (a >> 4) & 0x0F
                hl += 1
                v = s(hl)
                hl += 1
                if mq[ix + 0x13] & 0x80:
                    v = (-v) & 0xFF
                mq[ix + 0x0C] = v
                mq[ix + 0x0D] = s(hl)
                hl += 1
                self._save_ptr(ix, hl)
                return True
            case = (~a) & 0xFF
            L = mq[ix + 0x10]
            if case == 0x00:        # case_0E49 make inactive
                self._make_inactive(ix)
                return None
            elif case == 0x01:      # case_0B16 attack elements breaking formation
                cy = (mq[ix + 0x13] >> 7) & 1
                x = self.sposn[FIGHTER]
                if x == 0:
                    x = 0x80
                if not cy:
                    x = ((-x) + 0xF2) & 0xFF
                x = (x + 0x0E) & 0xFF
                h = x // 0x1E
                mq[ix + 0x0D] = s(hl + h)
                hl += 9
                self._save_ptr(ix, hl)
                return True
            elif case == 0x02:      # case_0B46 jump
                hl = s(hl + 1) | (s(hl + 2) << 8)
                continue
            elif case == 0x03:      # case_0B4E dive: set target y
                e = s(hl + 1)
                hl += 2
                mq[ix + 0x06] = e
                mq[ix + 0x07] = 0
                mq[ix + 0x13] |= 0x20
                self._save_ptr(ix, hl)
                return True
            elif case == 0x04:      # case_0AA0 head for home
                self._case_0AA0(ix)
                hl += 1
                continue
            elif case == 0x05:      # case_0BD1
                c = self.b92A0[0x0A]
                a2 = ((self.task0[0x1D] - 1) & 0xFF) & c
                if a2 == 0:
                    hl = s(hl + 1) | (s(hl + 2) << 8)
                else:
                    hl += 3
                continue
            elif case == 0x06:      # case_0B5F re-enter from top at column
                col = self.home_rc(L + 1)
                a2 = self.hpos_sp[col]
                mq[ix + 0x03] = a2 >> 1
                if self.b92A0[0x0A]:
                    self.snd.fx(0x13)
                return self._finalize_skip(ix, hl + 1)
            elif case == 0x07:      # case_0B87
                mq[ix + 0x01] = 0x9C
                return self._finalize_skip(ix, hl + 1)
            elif case == 0x08:      # case_0B98
                if (L & 0x38) == 0x38:
                    hl = s(hl + 1) | (s(hl + 2) << 8)
                else:
                    hl += 3
                continue
            elif case == 0x09:      # case_0BA8 free flight
                a2 = s(hl + 1)
                hl += 1
                if mq[ix + 0x13] & 0x80:
                    a2 = (-(a2 + 0x80)) & 0xFF
                v = a2 << 2
                mq[ix + 0x04] = v & 0xFF
                mq[ix + 0x05] = (v >> 8) & 0xFF
                mq[ix + 0x0E] = 0x1E
                mq[ix + 0x0F] = self.b92C0[8]
                return self._finalize_skip(ix, hl + 1)
            elif case == 0x0A:      # case_0942
                self.obj[L] = 3
                hl += 1
                continue
            elif case == 0x0B:      # case_0A53 capture boss starts its dive
                a2 = ((self.sposn[FIGHTER] + 3) & 0xF8) + 1
                if a2 < 0x29:
                    a2 = 0x29
                if a2 >= 0xCA:
                    a2 = 0xC9
                self.cs[0] = a2
                h16 = self.c_0E5B(0x48, a2 >> 1, mq[ix + 0x01], mq[ix + 0x03]) >> 1
                mq[ix + 0x04] = h16 & 0xFF
                mq[ix + 0x05] = (h16 >> 8) & 0xFF
                self.cs[1] = 0
                self.task0[0x19] = 1
                self.p["cboss_slot"] = ix
                hl += 1
                continue
            elif case == 0x0C:      # case_0A01 aim at fighter
                x = self.sposn[FIGHTER]
                if x < 0x1E:
                    x = 0x1E
                if x >= 0xD1:
                    x = 0xD1
                a2 = (x >> 1) - mq[ix + 0x03]
                borrow = 1 if a2 < 0 else 0
                a2 &= 0xFF
                a2 = (borrow << 7) | (a2 >> 1)
                if mq[ix + 0x13] & 0x80:
                    a2 = (-a2) & 0xFF
                a2 = (a2 + 0x18) & 0xFF
                if a2 & 0x80:
                    a2 = 0
                if a2 >= 0x30:
                    a2 = 0x2F
                h = a2 // 6 + 1
                mq[ix + 0x0D] = s(hl + h)
                hl += 9
                self._save_ptr(ix, hl)
                return True
            elif case == 0x0D:      # case_097B bonus-bee split
                hl = self._case_097B(ix, hl)
                continue
            elif case == 0x0E:      # case_0968
                row = self.home_rc(L)
                mq[ix + 0x01] = (self.hpos_t[row + 1] + 0x20) & 0xFF
                return self._finalize_skip(ix, hl + 1)
            elif case in (0x0F, 0x10):   # case_0955 / case_094E
                flag = self.nsp[8] if case == 0x0F else self.nsp[9]
                if flag:
                    hl = s(hl + 1) | (s(hl + 2) << 8)
                    return self._finalize_skip(ix, hl)
                return self._finalize_skip(ix, hl + 3)
            else:
                self._make_inactive(ix)
                return None
        self._make_inactive(ix)
        return None

    def _case_097B(self, ix, hl):
        mq = self.mq
        e = mq[ix + 0x10]
        new = None
        for k in range(4):
            l = 0x38 + 2 * k
            if self.obj[l] & 0x80:
                new = l
                break
        if new is None:
            return hl + 3
        self.scode[new] = self.scode[e]
        self.scode[new + 1] = self.scode[e + 1]
        iy = None
        for n in range(NSLOTS - 1, -1, -1):
            if not (mq[n * QSIZE + 0x13] & 1):
                iy = n * QSIZE
                break
        if iy is None:
            return hl + 3
        mq[iy:iy + 6] = mq[ix:ix + 6]
        mq[iy + 0x0C:iy + 0x10] = mq[ix + 0x0C:ix + 0x10]
        mq[iy + 0x13] = mq[ix + 0x13]
        mq[iy + 0x08] = self.s(hl + 1)
        mq[iy + 0x09] = self.s(hl + 2)
        mq[iy + 0x0A] = 1
        mq[iy + 0x0B] = 2
        mq[iy + 0x0D] = 1
        mq[iy + 0x10] = new
        self.obj[new] = 9
        self.obj[new + 1] = iy
        return hl + 3

    def _case_0AA0(self, ix):
        mq = self.mq
        L = mq[ix + 0x10]
        self.obj[L] = 9
        row = self.home_rc(L)
        col = self.home_rc(L + 1)
        b = self.hpos_t[col]
        e = self.hpos_t[col + 1]
        c = self.hpos_t[row]
        d = self.hpos_t[row + 1]
        e >>= 1
        mq[ix + 0x11] = b
        mq[ix + 0x12] = c
        yv = (mq[ix + 0x00] | (mq[ix + 0x01] << 8)) + s8(c) * 128
        yv &= 0xFFFF
        mq[ix + 0x00] = yv & 0xFF
        mq[ix + 0x01] = yv >> 8
        xv = (mq[ix + 0x02] | (mq[ix + 0x03] << 8)) - s8(b) * 128
        xv &= 0xFFFF
        mq[ix + 0x02] = xv & 0xFF
        mq[ix + 0x03] = xv >> 8
        hl = self.c_0E5B(d, e, yv >> 8, xv >> 8)
        hl >>= 1
        mq[ix + 0x04] = hl & 0xFF
        mq[ix + 0x05] = hl >> 8
        mq[ix + 0x06] = d
        mq[ix + 0x07] = e
        mq[ix + 0x13] |= 0x40

    def c_0E5B(self, d, e, h, l):
        """Determine heading angle from (h,l) towards (d,e)."""
        a = (e - l) & 0xFF
        b = 0
        if e < l:
            b |= 1
            a = (-a) & 0xFF
        c = a
        a = d - h
        if a < 0:
            b = (b ^ 1) | 2
            a = (-a) & 0xFF
        a &= 0xFF
        cy_cmp = 1 if a < c else 0
        rla = ((a << 1) | cy_cmp) & 0xFF
        cy = ((rla ^ b) & 1)
        cy ^= 1
        b = ((b << 1) | cy) & 0xFF
        if cy_cmp:
            a, c = c, a
        hl = div16(c << 8, a)
        hh = (hl >> 8) & 0xFF
        ll = hl & 0xFF
        if (hh ^ b) & 1:
            ll = (~ll) & 0xFF
        return (b << 8) | ll

    def _flite_cont(self, ix):
        mq = self.mq
        L = mq[ix + 0x10]
        f13 = mq[ix + 0x13]
        if f13 & 0x40:
            home = False
            a = (mq[ix + 0x01] - mq[ix + 0x06]) & 0xFF
            ok = True
            if a != 0:
                if a & 0x80:
                    a = (-a) & 0xFF
                a = (a - 1) & 0xFF
                ok = (a == 0)
            if ok:
                a = (mq[ix + 0x03] - mq[ix + 0x07]) & 0xFF
                if a == 0:
                    home = True
                else:
                    if a & 0x80:
                        a = (-a) & 0xFF
                    if ((a - 1) & 0xFF) == 0:
                        home = True
            if home:
                self._imhome(ix)
                return
        if mq[ix + 0x13] & 0x20:
            a = (mq[ix + 0x01] - mq[ix + 0x06]) & 0xFF
            if a == 0 or a == 0xFF:
                mq[ix + 0x0D] = 1
                mq[ix + 0x13] &= ~0x20
        # l_0C46: advance rotation angle
        b = mq[ix + 0x0C]
        e = mq[ix + 0x04]
        ssum = e + b
        mq[ix + 0x04] = ssum & 0xFF
        d = mq[ix + 0x05]
        cy = ssum >> 8
        if cy ^ (b >> 7):
            mq[ix + 0x05] = (d + (1 if not (b & 0x80) else -1)) & 0xFF
        # determine sprite code
        a = e
        c = d
        if c & 1:
            a = (~a) & 0xFF
        a2 = a + 21
        if a2 > 0xFF:
            tile = 6
        else:
            a2 &= 0xFF
            t = (a2 >> 1)
            t = t + (t >> 1)
            tile = (t >> 5) & 7
        self.scode[L] = (self.scode[L] & 0xF8) | tile
        # sprite ctrl (flips)
        c1 = ((c >> 1) | ((c & 1) << 7)) & 0xFF
        a = (c ^ c1)
        a = (a + 1) & 0xFF
        cy = c1 & 1
        a = ((a << 1) | cy) & 0x03
        self.sctrl[L] = a
        # choose x or y displacement this frame
        mag = mq[ix + 0x0A] if (self.frame[0] & 1) else mq[ix + 0x0B]
        if mag:
            d2 = d & 3
            e7 = (e >> 7) & 1
            e_rot = ((e << 1) | e7) & 0xFF
            d_adj = (d2 << 1) | e7
            primary_y = ((d2 ^ d_adj) & 1)
            ptr = 0 if primary_y else 2
            d_inc = d_adj + 1
            a = mag
            if d_inc & 4:
                a = (-a) & 0xFF
            v = (mq[ix + ptr] | (mq[ix + ptr + 1] << 8)) + s8(a) * 128
            v &= 0xFFFF
            mq[ix + ptr] = v & 0xFF
            mq[ix + ptr + 1] = v >> 8
            other = ptr ^ 2
            ll = e_rot >> 1
            if e_rot & 1:
                ll ^= 0x7F
            prod = (ll * mag) & 0xFFFF
            t = ((d_adj ^ 2) - 1) & 0xFF
            if t & 4:
                prod = (-prod) & 0xFFFF
            v = (mq[ix + other] | (mq[ix + other + 1] << 8)) + prod
            v &= 0xFFFF
            mq[ix + other] = v & 0xFF
            mq[ix + other + 1] = v >> 8
        self._posn_set(ix)
        self._bomb_check(ix)

    def _posn_set(self, ix):
        mq = self.mq
        L = mq[ix + 0x10]
        f13 = mq[ix + 0x13]
        x = ((mq[ix + 0x03] << 1) | (1 if mq[ix + 0x02] > 0x7F else 0)) & 0xFF
        if f13 & 0x40:
            x = (x + mq[ix + 0x11]) & 0xFF
        self.sposn[L] = x
        b0 = 1 if mq[ix + 0x00] > 0x7F else 0
        a = (mq[ix + 0x01] + 0x4F) & 0xFF
        y9 = (0x1FF - ((a << 1) | b0)) & 0x1FF
        if f13 & 0x40:
            y9 = (y9 + s8(mq[ix + 0x12])) & 0x1FF
        self.sposn[L + 1] = y9 & 0xFF
        self.sctrl[L + 1] = (self.sctrl[L + 1] & 0xFE) | (y9 >> 8)

    def _bomb_check(self, ix):
        mq = self.mq
        mq[ix + 0x0E] = (mq[ix + 0x0E] - 1) & 0xFF
        if mq[ix + 0x0E]:
            return
        f = mq[ix + 0x0F]
        mq[ix + 0x0F] = f >> 1
        ok = (f & 1) and mq[ix + 0x01] >= 0x4C and self.task0[0x15] \
            and self.tmrs[1] == 0
        if ok:
            for k in range(8):
                bl = BOMB0 + 2 * k
                if self.obj[bl] == INACTIVE:
                    self._drop_bomb(ix, bl)
                    break
        mq[ix + 0x0E] = self.b92E2[0]

    def _drop_bomb(self, ix, bl):
        L = self.mq[ix + 0x10]
        self.obj[bl] = 6
        bx = self.sposn[L]
        self.sposn[bl] = bx
        ylo = self.sposn[L + 1]
        self.sposn[bl + 1] = ylo
        y8 = self.sctrl[L + 1] & 1
        self.sctrl[bl + 1] = (self.sctrl[bl + 1] & 0xFE) | y8
        b = (y8 << 7) | (ylo >> 1)
        fx = self.sposn[FIGHTER]
        dx = fx - bx
        left = dx < 0
        dx = abs(dx) & 0xFF
        a = 0x95 - b
        if a < 0:
            a = -a
        a &= 0xFF
        hl = div16((dx << 8) | ((bl + 1) & 0xFF), a)
        hl = (hl + (hl >> 2)) >> 2
        if hl >> 8 or (hl & 0xFF) >= 0x60:
            rate = 0x60
        else:
            rate = hl & 0xFF
        rate = ((1 if left else 0) << 7) | (rate >> 1)
        k = (bl + 8) & 0x0F
        self.b92B0[k] = rate
        self.b92B0[k + 1] = 0

    def _imhome(self, ix):
        mq = self.mq
        L = mq[ix + 0x10]
        mq[ix + 0x13] &= ~1
        mq[ix + 0x00] = 0
        mq[ix + 0x02] = 0
        self.obj[L] = 2
        a = (self.scode[L + 1] + 1) & 7
        if a >= 5:
            c = self.p["bbee_clr_a"]
            self.scode[L] = ((c & 0xF8) + 6) & 0xFF
            self.scode[L + 1] = c & 7
            self.p["bbee_obj"] = 1
        mq[ix + 0x01] = mq[ix + 0x06]
        mq[ix + 0x03] = mq[ix + 0x07]
        self._posn_set(ix)
        self._bomb_check(ix)

    # ------------------------------------------------------------------
    def f_06F5(self):
        self._rckt_man(4, ROCKET0)
        self._rckt_man(5, ROCKET1)

    def _rckt_man(self, k, r):
        if self.sposn[r] == 0:
            return
        b = self.b92A0[k]
        dy = b & 7
        dx = 6
        if b & 0x80:
            dx, dy = dy, dx
        if b & 0x40:
            dx = -dx
        x = (self.sposn[r] + dx) & 0xFF
        self.sposn[r] = x
        if x >= 0xF0:
            self.sposn[r] = 0
            self.sctrl[r] = 0
            return
        if b & 0x20:
            dy = -dy
        y = self.sposn[r + 1] + dy
        if y > 0xFF or y < 0:
            self.sctrl[r + 1] ^= 1
        self.sposn[r + 1] = y & 0xFF
        y81 = ((self.sctrl[r + 1] & 1) << 7) | (self.sposn[r + 1] >> 1)
        if y81 < 0x14 or y81 >= 0x9C:
            self.sposn[r] = 0
            self.sctrl[r] = 0
            return
        start = 0x08 if self.task0[0x1D] else 0x00
        self._hitd_det_rckt(r, x, y81, start)

    def _hitd_det_rckt(self, r, rx, ry, start):
        for l in range(start, 0x60, 2):
            if (self.notif[l] | self.obj[l]) & 0x80:
                continue
            st = self.obj[l]
            if (st & 0xFE) == 4:
                continue
            y81 = ((self.sctrl[l + 1] & 1) << 7) | (self.sposn[l + 1] >> 1)
            if ((y81 - ry - 3) & 0xFF) + 6 <= 0xFF:
                continue
            flying = ((st - 1) & 0xFE) != 0
            sx = self.sposn[l]
            if self.p["two_ship"]:
                t = (sx - rx - 20) & 0xFF
                if t + 11 > 0xFF:
                    hit = True
                else:
                    t = (t + 11) & 0xFF
                    if t + 4 > 0xFF:
                        hit = False
                    else:
                        t = (t + 4) & 0xFF
                        hit = t + 11 > 0xFF
            else:
                hit = ((sx - rx - 6) & 0xFF) + 11 > 0xFF
            if not hit:
                continue
            self.p["hit_ct"] += 1
            if self._hitd_dspchr(l, r + 1, flying, rocket=True):
                return

    def _hitd_dspchr(self, l, e, flying, rocket):
        """Common hit dispatcher. Returns True if the caller should stop."""
        self.sposn[e] = 0
        self.sctrl[e] = 0
        c = self.scode[l + 1]
        if c == 0:
            # green boss: first hit turns it blue
            self.scode[l + 1] = 1
            self.snd.fx(0x04, 1)
            return False
        if c == 0x0B:
            self.sposn[l] = 0
            self.obj[l] = INACTIVE
            return True
        if flying:
            slot = self.obj[l + 1]
            if slot + 0x13 < len(self.mq):
                self.mq[slot + 0x13] = 0
            self.flyng_hits_round += 1
            self.flying_hit_cnt = (self.flying_hit_cnt - 1) & 0xFF
            if self.flying_hit_cnt == 0:
                self.notif[l] = self.chllg_attrib[1]
                self.collsn[0x0F] += self.chllg_attrib[0]
                self._tail(l, c, flying)
                return False
            if c == 7:
                self.notif[l] = 0xB8
                self._tail(l, c, flying)
                return False
            if self.p["bbee_obj"] == l or (l & 0x38) == 0x38:
                self.X3[0] = (self.X3[0] - 1) & 0xFF
                if self.X3[0] == 0:
                    self.collsn[0x0F] += self.X3[1]
                    self.notif[l] = self.X3[2]
                else:
                    self.notif[l] = 0x81
                self._tail(l, c, flying)
                return False
            if c == 1:
                k = l & 7
                if self.obj[k] == 9:
                    slot = self.obj[k + 1]
                    if slot + 0x13 < len(self.mq):
                        self.mq[slot + 0x13] = 0
                    self.scode[k + 1] = 9          # white ship
                    self.p["cboss_obj"] = k
                    self.obj[k] = 0
                    self.cs[1] = 0
                    self.task0[0x1D] = 1           # f_2000 rescued ship lands
                    self.cs[3] = 1
                    self.snd.fx(0x11)
                self.tmrs[1] = 6
                k = l & 7
                self.collsn[0x0F] += self.bscode[k]
                self.notif[l] = self.bscode[k + 1]
                self._tail(l, c, flying)
                return False
        self.notif[l] = 0x81
        self._tail(l, c, flying)
        return False

    def _tail(self, l, c, flying):
        """l_07DF: capture-boss bookkeeping, sound, hit multipliers."""
        if self.p["cboss_obj"] == l:
            self.p["cboss_cflag"] = 0
            self.p["cboss_obj"] = 1
        snd = 6 if c == 7 else ((c - 1) & 3)
        self.snd.fx(0x01 + snd)
        if c == 7:
            self.p["cboss_cflag"] = 0
        idx = c & 0x0F
        self.collsn[idx] += 2 if flying else 1

    # ------------------------------------------------------------------
    def f_05EE(self):
        """Fighter collision detection."""
        if not self.task0[0x14]:
            return
        self.no_restart = 1
        if self.p["two_ship"] and self.sposn[FIGHTER2]:
            old2 = (self.sposn[FIGHTER2], self.sposn[FIGHTER2 + 1])
            if self._hitd_fghtr_notif(FIGHTER2):
                self._fghtr_hit(FIGHTER2, old2)
                self.p["cboss_cflag"] = 0
        if self.sposn[FIGHTER] == 0:
            return
        old = (self.sposn[FIGHTER], self.sposn[FIGHTER + 1])
        if not self._hitd_fghtr_notif(FIGHTER):
            return
        if self.p["two_ship"]:
            # left ship lost: the right one carries on as a single fighter
            self.p["cboss_cflag"] = 0
            self.sposn[FIGHTER] = self.sposn[FIGHTER2]
            self._fghtr_hit(FIGHTER2, (old[0], self.sposn[FIGHTER2 + 1]))
            return
        self.task0[0x14] = 0
        self.task0[0x15] = 0
        self.task1[5] = 0
        self.no_restart = 0
        self._fghtr_hit(FIGHTER, old)

    def _hitd_fghtr_notif(self, f):
        if self.obj[f] == 8:
            return False
        fx = self.sposn[f]
        fy = ((self.sctrl[f + 1] & 1) << 7) | (self.sposn[f + 1] >> 1)
        hit = False
        if self.task0[0x08]:
            rng = range(0x38, 0x40, 2)
        else:
            rng = range(0x00, 0x60, 2)
        for group in (rng, range(BOMB0, BOMB0 + 16, 2)):
            for l in group:
                if (self.notif[l] | self.obj[l]) & 0x80:
                    continue
                if (self.obj[l] & 0xFE) == 4:
                    continue
                x = self.sposn[l]
                if x == 0:
                    continue
                if ((x - fx - 7) & 0xFF) + 13 <= 0xFF:
                    continue
                y81 = ((self.sctrl[l + 1] & 1) << 7) | (self.sposn[l + 1] >> 1)
                if ((y81 - fy - 4) & 0xFF) + 7 <= 0xFF:
                    continue
                hit = True
                if self._hitd_dspchr(l, f, True, rocket=False):
                    break
        return hit

    def _fghtr_hit(self, f, old):
        x, y = old
        self.sposn[f] = (x - 8) & 0xFF
        self.sposn[f + 1] = (y - 8) & 0xFF
        self.scode[f + 1] = 0x0B
        self.scode[f] = 0x20
        self.obj[f] = 8
        self.obj[f + 1] = 0x0F
        self.sctrl[f] = 0x0C
        self.p["two_ship"] = 0
        self.snd.fx(0x19)
        if not self.no_restart:
            self.restart_flag = 1

    # ==================================================================
    # tractor beam / capture / rescue  (gg1-3.s f_2000 .. f_2222, gg1-2 f_19B2)
    # ==================================================================
    def f_21CB(self):
        """Capture boss diving: wait for it to stop and turn, then start the beam."""
        p = self.p
        e = p["cboss_obj"]
        if self.obj[e] != 9:
            self.task0[0x19] = 0
            p["cboss_cflag"] = 0
            return
        ix = p["cboss_slot"]
        mq = self.mq
        if mq[ix + 0x0A]:
            return
        mq[ix + 0x0C] = 0xF4 if (mq[ix + 0x05] & 1) else 0x0C
        ang = ((mq[ix + 0x05] & 1) << 7) | (mq[ix + 0x04] >> 1)
        if ((ang - 0x78) & 0xFF) >= 0x10:
            return
        p["captr_flag"] = self.nsp[6]
        mq[ix + 0x0C] = 0
        self.task0[0x19] = 0
        self.cs[1] = 0
        self.glbls_0D = 0
        self.task0[0x18] = 1
        self.cs[2] = 1
        self.cs[3] = 1

    def _beam_row_off(self, c):
        """c_238A: tile RAM offset of beam row c (leftmost column)."""
        a1 = (0x10 - self.cs[0]) & 0xFF
        return ((a1 >> 3) * 0x20 + 0x14 + c) & 0x3FF

    def _beam_row(self, c, src):
        off = self._beam_row_off(c)
        for k in range(6):
            self.tiles[off & 0x3FF] = self.m(src + k) if src is not None else 0x24
            off -= 0x20

    def f_2222(self):
        """Boss tractor beam."""
        p = self.p
        cs = self.cs
        f = self.frame[0]
        if (f & 3) == 0:
            # cycle the beam colours (colour RAM, 6 columns x 10 rows)
            a0 = (-cs[0] - 0x18) & 0xFF
            base = (a0 >> 3) * 0x20 + 0x15
            v = (f >> 2) & 3
            if v == 0:
                v = 1
            v += 0x17
            for col in range(6):
                for r in range(10):
                    self.tcolor[(base + col * 0x20 + r) & 0x3FF] = v
        if not (cs[1] & 0x80):
            if self.obj[p["cboss_obj"]] != 9:
                # l_2327: shot the boss while it was beaming
                p["captr_flag"] = 3
                cs[1] = 0x80
                cs[3] = 0
                cs[2] = 1
                self.task0[0x14] = 1
                return
        cs[2] = (cs[2] - 1) & 0xFF
        if cs[2]:
            self._beam_check_ship()
            return
        cs[2] = p["captr_flag"]
        if cs[1] & 0x80:
            cs[1] = (cs[1] + 1) & 0xFF
            a = cs[1] & 0x0F
            if a == 0x0B:
                self.task0[0x18] = 0
                self.fx[0x05] = self.fx[0x06] = 0
                p["cboss_cflag"] = 0
                return
            self._beam_row(a, None)
            return
        self.snd.fx(0x05, p["captr_flag"])
        self.mq[p["cboss_slot"] + 0x0D] = 0xFF     # hold the boss in place
        cs[1] = (cs[1] + 1) & 0xFF
        a = cs[1] & 0x0F
        if a == 0x0B:
            if cs[1] & 0x40:
                if self.glbls_0D and not (cs[1] & 0x20):
                    cs[1] = 0x68
                    return
                # l_22E3: beam finished
                self.task0[0x18] = 0
                self.fx[0x05] = self.fx[0x06] = 0
                slot = p["cboss_slot"]
                if self.glbls_0D:
                    self.mq[slot + 0x08] = S_FLV_CBOSS_HOME & 0xFF
                    self.mq[slot + 0x09] = S_FLV_CBOSS_HOME >> 8
                    self.task0[0x11] = 1
                    cs[4] = 1
                else:
                    p["cboss_cflag"] = 0
                    p["cboss_obj"] = 1
                    self.mq[slot + 0x0D] = 1
                return
            cs[2] = 0x40              # full beam: hold
            cs[1] = 0x40
            return
        if cs[1] & 0x40:
            self._beam_row(0x0B - a, None)          # retracting
        else:
            self._beam_row(a, A_BEAM_TILES + 6 * (a - 1))   # extending

    def _beam_check_ship(self):
        """l_233D: is the fighter under the full beam?"""
        cs = self.cs
        if cs[1] != 0x40:
            return
        b = self.sposn[FIGHTER]
        if ((cs[0] - b + 0x1B) & 0xFF) >= 0x36:
            return
        if not (((self.restart_flag ^ 1) & self.task0[0x14]) & 0xFF):
            return
        self.task0[0x14] = 0
        self.task1[5] = 0
        self.restart_flag = 0
        self.task0[0x1C] = 1
        self.fx[0x05] = 0
        self.snd.fx(0x06)
        self.p["captr_flag"] = 0x0A

    def c_2188(self, l):
        """Spin a ship (captured or rescued). Returns 1 when the spin completes."""
        a = self.sctrl[l]
        c = ((a >> 1) ^ a) & 0xFF
        a = self.scode[l] & 7
        if a == 6 and c == 0 and self.cs[3] == 0:
            return 1
        for _ in range(16):
            if c & 1:
                if a != 0:
                    self.scode[l] = (self.scode[l] - 1) & 0xFF
                    break
            else:
                if a != 6:
                    self.scode[l] = (self.scode[l] + 1) & 0xFF
                    break
            c = (c - 1) & 0xFF
            if c & 0x80:
                c = 3
        a = c
        if a & 2:
            a ^= 1
        self.sctrl[l] = a
        return 0

    def f_20F2(self):
        """The beam pulls the fighter up to the boss."""
        cs = self.cs
        b = self.c_2188(FIGHTER)
        if b & 1:
            if not self.task0[0x15]:
                self.glbls_0D = 1           # connected
                self._f_20F2_done(escaped=False)
                return
            self._f_20F2_drop(b)
            return
        if cs[1] & 0x80:
            self._f_20F2_drop(b)
            return
        if cs[3] == 0:
            return
        bx = self.sposn[self.p["cboss_obj"]]
        sx = self.sposn[FIGHTER]
        if bx != sx:
            self.sposn[FIGHTER] = (sx + (1 if not ((bx - sx) & 0x80) else -1)) & 0xFF
        y = (self.sposn[FIGHTER + 1] - 1) & 0xFF
        self.sposn[FIGHTER + 1] = y
        if y == 0xFF:
            self.sctrl[FIGHTER + 1] ^= 1
        if y == 0xE6:
            self.task0[0x15] = 0            # no more firing
        elif y == 0xE0:
            cs[3] = 0
            self.scode[FIGHTER + 1] = 7     # the ship turns red

    def _f_20F2_drop(self, b):
        """l_215D: boss shot while beaming - the fighter drops back down."""
        y = self.sposn[FIGHTER + 1]
        if y == 0x29:
            if b - 1 == 0:
                self._f_20F2_done(escaped=True)
            return
        y = (y + 1) & 0xFF
        self.sposn[FIGHTER + 1] = y
        if y == 0:
            self.sctrl[FIGHTER + 1] ^= 1

    def _f_20F2_done(self, escaped):
        self.task0[0x1C] = 0
        self.task1[5] = 1
        if escaped:
            # (port) make sure the escaped fighter can shoot again
            self.task0[0x15] = 1
            self.task0[0x14] = 1

    def f_19B2(self):
        """Fighter captured: message, then the ship rides home with its captor."""
        p = self.p
        cs = self.cs
        if cs[4]:
            # l_19D2: the fighter becomes an enemy object above its boss
            self.captured_text = True
            self.tmrs[1] = 6
            k = p["cboss_obj"] & 7
            self.sposn[k] = self.sposn[FIGHTER]
            self.sposn[FIGHTER] = 0
            self.sposn[k + 1] = self.sposn[FIGHTER + 1]
            self.sctrl[k + 1] = self.sctrl[FIGHTER + 1]
            self.scode[k + 1] = 7
            self.scode[k] = 7
            cs[1] = 0
            cs[4] = 0
            return
        a = self.tmrs[1]
        if a:
            if a == 4:
                self.tmrs[1] = 3
                self.snd.fx(0x09, 3)
            self.mq[p["cboss_slot"] + 0x0D] = 4    # captor waits while the text shows
            return
        self.captured_text = False
        L = p["cboss_obj"]
        e = L & 7
        if self.obj[L] == 9:
            self.sposn[e] = self.sposn[L]
            y = self.sposn[L + 1] + 0x10
            self.sposn[e + 1] = y & 0xFF
            self.sctrl[e + 1] = self.sctrl[L + 1] ^ (1 if y > 0xFF else 0)
            return
        # l_1A3F: captor is home; lift the ship into its slot above the boss
        a = cs[1]
        if a == 0:
            self.scode[e] = 6
        cs[1] = (cs[1] + 1) & 0xFF
        if a == 0x24:
            self.task0[0x11] = 0
            self.fx[0x09] = 0
            self.obj[e] = 1
            p["cboss_obj"] = 1
            self.restart_flag = 2
            return
        y = self.sposn[e + 1] - 1
        self.sposn[e + 1] = y & 0xFF
        if y < 0:
            self.sctrl[e + 1] ^= 1

    def f_2000(self):
        """Rescued ship spins, drops down and docks beside the fighter."""
        p = self.p
        cs = self.cs
        L = p["cboss_obj"]
        if self.obj[L] != 0:
            self.task0[0x1D] = 0
            self.fx[0x11] = 0
            return
        if cs[1] == 0:
            cs[1] = 1
            self.tmrs[1] = 2
            return
        if cs[1] == 1:
            cs[3] = self.tmrs[1] | self.flying_nbr
            if self.c_2188(L) != 1:
                return
            self.task0[0x14] = 0
            self.task0[0x15] = 0
            self.task1[5] = 0
            cs[1] = 2
            return
        x = self.sposn[L]
        if x != 0x80:
            self.sposn[L] = (x - 1 if not ((x - 0x80) & 0x80) else x + 1) & 0xFF
        else:
            y = self.sposn[L + 1]
            if y == 0x29 and self.sctrl[L + 1] == 1:
                cs[1] = 3
            else:
                y = (y + 1) & 0xFF
                self.sposn[L + 1] = y
                if y == 0:
                    self.sctrl[L + 1] ^= 1
        c = (self.scode[FIGHTER] - 6) & 0xFF
        if c == 0:
            fx = self.sposn[FIGHTER]
            if fx != 0x71:
                self.sposn[FIGHTER] = (fx - 1 if not ((fx - 0x71) & 0x80) else fx + 1) & 0xFF
                return
        if cs[1] != 3:
            return
        # ships join
        self.sposn[L] = 0
        if c == 0:
            p["two_ship"] = 1
            de = FIGHTER2 + 1
        else:
            de = FIGHTER + 1
            p["cboss_cflag"] = 0
        self.sposn[de] = self.sposn[L + 1]
        self.sctrl[de] = self.sctrl[L + 1]
        self.obj[L] = INACTIVE
        self.scode[de - 1] = 6
        self.scode[de] = 9
        self.sposn[de - 1] = 0x80
        self.task0[0x14] = 1
        self.task0[0x15] = 1
        self.task1[5] = 1
        self.task0[0x1D] = 0
        self.fx[0x11] = 0

    # ==================================================================
    # score (gctl_supv_score)
    # ==================================================================
    SCORE_LUT = (0x10, 0, 0, 0, 0, 0, 0, 0, 0x50, 0x08, 0x08, 0x08, 0x05, 0x08, 0x15, 0x00)

    def supv_score(self):
        gained = 0
        for i in range(16):
            n = self.collsn[i]
            if not n:
                continue
            v = self.SCORE_LUT[15 - i]
            pts = ((v >> 4) * 100 + (v & 0x0F) * 10)
            gained += n * pts
            self.collsn[i] = 0
        if gained:
            self.score += gained
            if self.score > self.hiscore:
                self.hiscore = self.score
            while self.score >= self.next_bonus:
                self.p["nships"] += 1
                self.next_bonus = (self.next_bonus + self.bonus_step
                                   if self.next_bonus > 20000 else 70000)
                self.snd.fx(0x0A)
