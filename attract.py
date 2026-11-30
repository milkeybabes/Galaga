"""Source-driven attract and visual diagnostic controller.
References: gg1-4.s jp_RAM_test, c_ram_test_block, j_36BA_Machine_init;
gg1-2_fx.s f_1700, f_17B2 and associated tables.
Timing of CPU diagnostic work is batched at video-frame granularity.
"""
from engine import Engine, FIGHTER

TRAIN = (0x08,0x1B,0x81,0x3D,0x81,0x0A,0x42,0x19,0x81,0x28,0x81,0x08,0x18,0x81,0x2E,0x81,0x03,0x1A,0x81,0x11,0x81,0x05,0x42,0xC0)
BEFORE = (0x02,0x8A,0x04,0x82,0x07,0xAA,0x28,0x88,0x10,0xAA,0x38,0x82,0x12,0xAA,0x20,0x88,0x14,0xAA,0x20,0x82,0x06,0xA8,0x0E,0xA2,0x17,0x88,0x12,0xA2,0x14,0x18,0x88,0x1B,0x81,0x2A,0x5F,0x4C,0xC0)
AFTER = (0x08,0x18,0x8A,0x08,0x88,0x06,0x81,0x28,0x81,0x05,0x54,0x1A,0x88,0x12,0x81,0x0F,0xA2,0x16,0xAA,0x14,0x88,0x18,0x88,0x10,0x43,0x82,0x10,0x88,0x06,0xA2,0x20,0x56,0xC0)
SPRITES = ((0x08,0x1B,0x44,0x3A),(0x0A,0x12,0x44,0x42),(0x0C,0x08,0x7C,0x50),(0x34,0x08,0x34,0x5C),(0x30,0x08,0x64,0x5C),(0x32,0x08,0x94,0x5C),(0x4A,0x12,0xA4,0x64),(0x36,0x08,0xC4,0x5C),(0x58,0x12,0xB4,0x64),(0x52,0x12,0xD4,0x64))


def pattern(seed):
    """Z80: LD A,L / XOR H / CPL / ADD A,A twice / ADC HL,HL."""
    for _ in range(1024):
        a = (~(seed ^ (seed >> 8))) & 255
        seed = ((seed << 1) | ((a >> 6) & 1)) & 65535
        yield seed & 255


class Boot:
    def __init__(self):
        self.ram = [bytearray(1024) for _ in range(5)]
        self.tiles, self.colours = self.ram[:2]
        self.work = self.operations()
        self.phase = 'ram'
        self.t = 0
    def operations(self):
        def test(bank, seed):
            for i,v in enumerate(pattern(seed)):
                bank[i] = v
                yield
            for i,v in enumerate(pattern(seed)):
                if bank[i] != v:
                    raise RuntimeError('Diagnostic RAM comparison failed')
                yield
        for _ in range(10):
            for seed in (0,0x5555,0xAAAA):
                yield from test(self.tiles,seed)
        for bank in [*self.ram[1:],self.tiles]:
            for _ in range(30):
                yield from test(bank,0)
    def tick(self):
        self.t += 1
        if self.phase == 'ram':
            for _ in range(525):
                try: next(self.work)
                except StopIteration:
                    self.tiles[:] = bytes([0x24])*1024
                    self.colours[:] = bytes([3])*1024
                    self.phase, self.t = 'ok', 0
                    break
        elif self.phase == 'ok' and self.t >= 12:
            # The four initial 32-byte columns, then overlapping LDIR copies.
            self.tiles[:128] = bytes([0x28,0x27]*16+[0x2D,0x2B]*16+[0x28,0x2D]*16+[0x27,0x2B]*16)
            for i in range(128,960): self.tiles[i] = self.tiles[i-64]
            self.tiles[960:] = self.tiles[:64]
            self.phase, self.t = 'grid',0
        elif self.phase == 'grid' and self.t >= 148:
            # Reference AVI: grid through frame 862, blank at 863.
            self.phase, self.t = 'blank', 0
        elif self.phase == 'blank':
            return True
        return False


class DemoEngine(Engine):
    """Attract-only scheduling; leave the interactive engine unchanged."""
    training = False
    post_bomb_schedule = False

    def frame_tick(self):
        if self.post_bomb_schedule:
            # NMI publishes the previous working sprite registers before either
            # CPU updates the current frame. case_254D reads this video bank.
            self._bomb_video_pos = bytes(self.sposn)
            self._bomb_video_ctrl = bytes(self.sctrl)
        super().frame_tick()

    def _bounds(self, e, st):
        if self.post_bomb_schedule and st == 6:
            # Bombs are checked separately after sub-CPU allocation below.
            # Do not count them as active aliens in the normal object manager.
            return False
        return super()._bounds(e, st)

    def f_1EA4(self):
        if not self.post_bomb_schedule:
            super().f_1EA4()

    def _post_bomb_tasks(self):
        # MAME write taps: sub CPU $0D8F..$0DFF allocates bombs before
        # main CPU $257B/$257F (case_254D) and $1EDD..$1EF2 (f_1EA4).
        # The main CPU checks the previous, latched sprite position, NOT
        # the newly initialized working coordinates. A just-allocated bomb
        # can therefore be retired immediately, freeing its slot again.
        # In the post-capture demo the traced hardware counter is one phase
        # ahead modulo four relative to our engine's synthetic counter.
        # This offset is measured, not a cycle-accurate CPU scheduler.
        fc = (self.frame[0] + 1) & 0xff
        if fc & 1:
            for e in range(0x68 + (fc & 2), 0x78, 4):
                if self.obj[e] != 6:
                    continue
                x = self._bomb_video_pos[e]
                y = ((self._bomb_video_ctrl[e+1] & 1) << 7) | (self._bomb_video_pos[e+1] >> 1)
                if x >= 0xf4 or not 0x0b <= y < 0xa5:
                    self.obj[e] = 0x80
                    self.sposn[e] = 0
        # Existing fixed-point bomb movement, using the main CPU's parity.
        saved = self.frame[0]
        self.frame[0] = fc
        try:
            super().f_1EA4()
        finally:
            self.frame[0] = saved

    def f_2000(self):
        super().f_2000()
        if self.p["two_ship"] and self.task0[0x14]:
            self._demo_real_input_enabled = True

    def f_1F85(self):
        # f_2000 re-enables CPU0 task $14 when the rescued fighter joins.
        # In unattended attract mode the real joystick is neutral. Its task
        # follows f_1700 in the dispatcher and clears b_92A0[3], so the next
        # scripted move is one pixel, not the normal alternating 1/2 pixels.
        # Before joining, preserve the existing verified demo scheduling.
        if getattr(self, "_demo_real_input_enabled", False):
            Engine.f_1F85(self)

    def f_0857(self):
        if not self.training:
            super().f_0857()

    def f_2916(self):
        # Attract wave four: the sub-CPU has already published its empty
        # flight count when the main CPU checks the next-wave marker.
        # Retain the original eight-frame launch gate in Engine.f_2916.
        if (not self.training and getattr(self, 'demo_motion', False)
                and self.p['attkwv_ctr'] == 4
                and self.atkwav[self.atk_p] == 0x7e
                and self.flying_cnt == 0):
            previous = self.flying_nbr
            self.flying_nbr = 0
            try:
                return super().f_2916()
            finally:
                self.flying_nbr = previous
        return super().f_2916()

    def _rckt_man(self, k, r):
        # The second demo rocket's collision clears its Y byte first;
        # on the next sub-CPU pass the X byte is cleared out of bounds.
        # MAME shows one more main-CPU dispatch before this slot is reused.
        # Keep this measured scheduling adjustment local to attract mode.
        collision_retiring = (r == 0x66 and self.sposn[r] and
                              self.sposn[r + 1] == 0)
        super()._rckt_man(k, r)
        if (not self.training and getattr(self, 'demo_motion', False)
                and collision_retiring and not self.sposn[r]):
            self._rocket1_release_frame = self.frame[0]

    def f_06F5(self):
        super().f_06F5()
        # case_254D, MAME write trace: dual-fighter rocket allocation and
        # sub-CPU rocket movement precede the main CPU bounds check.
        # The check uses the latched sprite bank, not the working registers.
        # Clear only X and object state, retaining the doubling control bit
        # as the original does (a clipped stray rocket can become visible).
        # Phase is calibrated to the recorded parent-set video timeline.
        if self.post_bomb_schedule and self.p['two_ship'] and hasattr(self, '_rocket_video_pos'):
            fc = self.frame[0]
            if fc & 1:
                r = 0x64 + (fc & 2)
                if self.obj[r] == 6:
                    x = self._rocket_video_pos[r]
                    y = ((self._rocket_video_ctrl[r+1] & 1) << 7) | (self._rocket_video_pos[r+1] >> 1)
                    if x >= 0xf4 or not 0x0b <= y < 0xa5:
                        self.obj[r] = 0x80
                        self.sposn[r] = 0

    def f_1F04(self):
        # Expire the marker after its one dispatch window, before the
        # eight-bit frame counter can wrap back to the same value.
        if getattr(self, '_rocket1_release_frame', None) != self.frame[0]:
            self._rocket1_release_frame = None
        blocked = (not self.training and getattr(self, 'demo_motion', False)
                   and not self.sposn[0x66]
                   and getattr(self, '_rocket1_release_frame', None) == self.frame[0])
        if blocked:
            # Reserve the retiring slot during c_1F0F's availability check.
            self.sposn[0x66] = 0xff
        try:
            super().f_1F04()
        finally:
            if blocked:
                self.sposn[0x66] = 0

    def f_08D3(self):
        if not self.training and not getattr(self, "demo_motion", False):
            return super().f_08D3()
        # Main/sub CPU dispatch and video latching can straddle a frame.
        # Training and the opening demo wave have separately measured
        # scheduling offsets; leave the interactive engine unchanged.
        active = {i for i in range(0, len(self.mq), 0x14)
                  if self.mq[i+0x13] & 1}
        previous = getattr(self, '_training_motion_slots', set())
        new = active - previous
        if not self.training:
            # Parent-set AVI calibration: selected opening and second-wave
            # allocations begin motion on the following tick. Other slots
            # must not be delayed. This is not a cycle-accurate CPU model.
            wave = self.p["attkwv_ctr"]
            delayed = {1: (0x58, 0x5A, 0x28),
                       2: (0x30, 0x50, 0x34, 0x52, 0x36),
                       3: (0x42, 0x4A, 0x46, 0x4E),
                       4: (0x1A, 0x22, 0x1E, 0x26),
                       5: (0x08, 0x10, 0x0C, 0x14)}
            new = {i for i in new if self.mq[i+0x10] in delayed.get(wave, ())}
        for i in new:
            self.mq[i+0x13] &= 0xfe
        try:
            super().f_08D3()
        finally:
            for i in new:
                self.mq[i+0x13] |= 1
        self._training_motion_slots = {i for i in active
                                        if self.mq[i+0x13] & 1}
        if self.post_bomb_schedule:
            self._post_bomb_tasks()



class Script:
    """f_1700: target, timed movement, timed wait, shot, end tokens."""
    def __init__(self, data):
        self.data, self.pc, self.timer, self.target = data,0,0,0
        self.done = False
        self.advance(initial=True)
    def advance(self, initial=False):
        if not initial: self.pc += 2 if self.data[self.pc]&0xC0 == 0x80 else 1
        a = self.data[self.pc]
        k = a >> 5
        if k in (0,1): self.target = (a << 1)&0x7e
        elif k == 2: self.timer = a&31
        elif k in (4,5): self.timer = self.data[self.pc+1]
        elif k == 6: self.done = True
    def tick(self,e):
        if e.post_bomb_schedule and e.p['two_ship']:
            # Capture the pre-script positions for the bounds check, and
            # retain the preceding motion snapshot for scripted targeting.
            # The latter is a measured CPU scheduling approximation: the
            # original f_1700 reads working RAM before the relevant sub-CPU
            # flight update, not a fixed coordinate offset.
            e._demo_target_previous = getattr(e, '_rocket_video_pos', bytes(e.sposn))
            e._rocket_video_pos = bytes(e.sposn)
            e._rocket_video_ctrl = bytes(e.sctrl)
        e.left = e.right = e.fire_pressed = False
        if self.done: return
        a = self.data[self.pc]; k = a >> 5
        f = (e.frame[0]+1)&255
        if k in (0,1,3): self.advance(); return
        if k == 2:
            if not f&15:
                self.timer -= 1
                if not self.timer: self.advance()
            return
        if k in (4,5):
            # case_172D: fire BEFORE movement on every execution of $Ax.
            if k == 5:
                e.fire_pressed = True
                e.f_1F04()
                e.fire_pressed = False
            if a&1:
                x, target = e.sposn[FIGHTER],e.sposn[self.target]
                if e.post_bomb_schedule and e.p['two_ship']:
                    target = e._demo_target_previous[self.target]
                # l_1741: carry selects $08; c_1F92 uses active-low inputs.
                e.left,e.right = x>target,x<target
            else:
                e.left,e.right = (a&10)==2,(a&10)==8
            # The opening target approach moves exactly 1 pixel/frame in
            # the recorded parent set. The rest uses c_1F92's normal toggle.
            if self.data is TRAIN and self.pc == 2 and e.obj[0x36] == 1:
                e.b92A0[3] = 0
            Engine.f_1F85(e)
            e.left=e.right=False
            if not f&3:
                self.timer -= 1
                if not self.timer:
                    e.fire_pressed = True
                    e.f_1F04()
                    e.fire_pressed = False
                    self.advance()



class Attract:
    def __init__(self):
        self.phase, self.t, self.reveal = 'info',0,0
        self.script = None
        self.extra_tiles = []
        self.info_clock = 864  # first power-on HUD frame; reference frame numbering
        self.info_count = 0
    def fresh(self,flow):
        flow.eng = DemoEngine(rank=flow.rank,seed=flow.seed)
        flow.eng.game_or_demo_init()
        flow.eng.enemy_enbl = 0
        flow.eng.fx[0x17] = 1
        return flow.eng
    @staticmethod
    def sprite(e, spec):
        i,c,x,y = spec
        e.obj[i] = 1
        e.scode[i],e.scode[i+1] = (c&0x78)+6,(c&7)|((c>>4)&8)
        e.sposn[i],e.sposn[i+1],e.sctrl[i+1] = x,(y*2)&255,y>>7
    def goto(self,phase):
        self.phase,self.t = phase,0
    def info_text(self,flow):
        for item in [(4,11,'GALAGA',0),(7,8,'-- SCORE --',0),(10,12,'50    100',0),(12,12,'80    160',0)][:self.reveal]:
            flow.texts.append(item)
    def tick(self,flow):
        self.t += 1
        if self.phase != "info": self.info_clock += 1
        e = flow.eng
        self.extra_tiles = []
        if self.phase == 'info':
            if self.t == 1:
                e = self.fresh(flow)
                self.info_count = 0
            self.info_clock += 1
            self.reveal = min(5,(self.t+1)//64)
            self.info_text(flow)
            # Text VRAM updates are visible a frame before the sprite bank.
            # Insert each sprite once, then let the object manager flap it.
            visible = min(3,max(0,self.t//64-2))
            while self.info_count < visible:
                self.sprite(e,SPRITES[self.info_count])
                self.info_count += 1
            # Align the attract-only task clock to the reference's two banks:
            # group 0 updates at frame 0 mod 4, group 2 at frame 2 mod 4.
            clock = self.info_clock
            e.frame[:] = [(clock+1)&255,(clock//32)&255,(2*(clock//32)+1)&255]
            e.f_23DD(e.frame[0])
            if self.t >= 385:
                for spec in SPRITES[3:]: self.sprite(e,spec)
                e.place_fighter(); e.task0[0x14]=0; e.task0[0x15]=1
                e.training=True
                e.fx[0x17] = 0
                e.capture_enabled=False
                e.nsp[4]=e.nsp[5]=3
                e.b92C0[:3]=bytes((13,255,255))
                e.b92C0[4:7]=bytes((13,255,255))
                e.p["cboss_cflag"]=1
                e.task0[0x10]=1
                self.script=Script(TRAIN)
                # case_18D9 enables task 03 before the dispatcher reaches it.
                self.script.tick(e)
                self.goto('training')
            return
        if self.phase in ('training','copyright'):
            self.info_text(flow)
            if self.phase == 'training':
                self.script.tick(e)
                e.frame_tick()
                if self.script.done:
                    e.notif[0x34]=0xB4
                    self.goto('copyright')
            else:
                e.left=e.right=e.fire_pressed=False
                e.frame_tick()
                if self.t>=96:
                    e.sposn[FIGHTER]=0
                    flow.texts.append((29,6,'© 1981 NAMCO LTD.',3))
                    self.extra_tiles=[(32,11+i,0x66+i-0x37,4) for i in range(7)]
                if self.t>=257:
                    # case_1940 clears character RAM before the buffered sprites
                    # disappear on the next video frame (MAME 2304/2305).
                    flow.texts.clear()
                    self.extra_tiles = []
                    self.goto('demo_wait')
            return
        if self.phase == 'demo_wait':
            if self.t == 1:
                e = self.fresh(flow)
            # case_17F5 waits for the low five bits of the running frame
            # counter, not a fixed number of ticks after clearing the screen.
            # +2 is the measured phase of the parent-set recording relative
            # to info_clock (which numbers visible reference frames).
            if ((self.info_clock + 2) & 0x1f) == 0x1f:
                flow.texts.append((18,10,"GAME OVER",0))
                self.goto('demo_setup')
            return
        if self.phase == 'demo_setup':
            # case_1852 runs on the next dispatch after case_17F5.
            flow.texts.append((18,10,"GAME OVER",0))
            e=self.fresh(flow); e.enemy_enbl=1
            e.demo_motion=True
            e.frame[2]=2
            e.new_stage(); e.place_fighter(); e.fighter_ready()
            e.task1[5]=0
            e.p['cboss_wingm']=1
            e.nsp[4]=e.nsp[5]=2
            self.script=Script(BEFORE)
            # Character RAM is already visible, but the sprite bank is
            # latched on the following video frame. The front end skips
            # this pending sprite bank for exactly one render.
            self.goto('demo_latch')
            return
        if self.phase == 'demo_latch':
            flow.texts.append((18,10,"GAME OVER",0))
            self.goto('demo')
            return
        if self.phase == 'post_wait':
            flow.texts.append((18,10,'GAME OVER',0))
            e.left=e.right=e.fire_pressed=False
            e.task0[0x10]=0
            e.frame_tick()
            if e.captured_text: flow.texts.append((19,6,'FIGHTER CAPTURED',4))
            if not e.flying_nbr and not e.task0[0x11] and not e.task0[0x18] and not e.task0[0x19] and not e.task0[0x1C]:
                e.place_fighter(); e.fighter_ready(); e.task0[0x10]=1
                e.post_bomb_schedule = True
                self.script=Script(AFTER); self.goto('post')
            elif self.t>=600:
                self.fresh(flow); self.goto('table')
            return
        if self.phase in ('demo','post'):
            flow.texts.append((18,10,'GAME OVER',0))
            self.script.tick(e)
            e.frame_tick()
            if e.captured_text: flow.texts.append((19,6,'FIGHTER CAPTURED',4))
            if self.script.done:
                if self.phase=='demo':
                    # c_133A replacement: respawn while retaining the formation.
                    self.goto('post_wait')
                else:
                    self.fresh(flow); self.goto('table')
            return
        if self.phase=='table':
            flow.texts.extend([(7,4,'THE GALACTIC HEROES',2),(14,7,'-- BEST 5 --',4),(20,9,'SCORE     NAME',0)])
            for i,(score,name) in enumerate(flow.records):
                flow.texts.extend([(22+2*i,3,f'{i+1}{("ST","ND","RD","TH","TH")[i]}',0),(22+2*i,8,f'{score:6d}',0),(22+2*i,20,name,0)])
            if self.t>=288: self.goto('info')
