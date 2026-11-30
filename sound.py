"""Native sound driver and waveform synthesis using standalone data."""
import random
import struct
import wave
from game_data import SOUND, WAVES

# addresses inside gg1_7b.2c (the disassembly's labels + 0x31 in this revision)
S_NDAT = 0x06DA      # d_06A9_ndat   note frequencies
S_PULSE = 0x06F4     # d_06C3        formation pulse sweeps
S_PARMS = 0x0734     # d_0703        per-sound (data idx, voices, first voice)
S_PTRS = 0x0779      # d_0748        pointers to effect sequences
S_MULT = 0x07D7      # d_07A6        per-sound tempo multiplier

SAMPLE_RATE = 48000
WSG_RATE = 96000     # 18.432 MHz / 6 / 32


def rotr4(v):
    return ((v >> 4) | (v << 4)) & 0xFF


class SoundDriver:
    # order in which c_nmi_proc services the one-shot effects (c_03F4/c_044A)
    ONE_SHOTS = (0x13, 0x0F, 0x03, 0x02, 0x04, 0x01)

    def __init__(self):
        self.data = SOUND
        self.waves = WAVES
        self.st = bytearray(0x40)      # b_9A00 sound_fx_status
        self.di = bytearray(0x40)      # b_9A30 snd_fx_dat_idx
        self.regs = bytearray(0x10)    # b_9A60 freq / volume nibbles
        self.r70 = bytearray(0x10)     # b_9A70
        self.r80 = bytearray(0x10)     # b_9A80
        self.actv = bytearray(0x20)    # b_9AC0 active flags
        self.w4 = 0
        self.w6 = 0
        self.pulse_ptr = S_PULSE
        self.sfr = bytearray(0x10)
        self.wave_sel = [0, 0, 0]
        self.acc = [0, 0, 0]

    def r(self, a):
        return self.data[a & 0x0FFF]

    def rw(self, a):
        return self.r(a) | (self.r(a + 1) << 8)

    # ------------------------------------------------------------------
    def nmi(self, fx, signage):
        """c_nmi_proc: one 120 Hz tick of the sound driver."""
        regs = self.regs
        for i in range(16):
            regs[i] = 0
        if fx[0x17]:
            for i in range(0x16):
                fx[i] = 0
            for i in range(0x17):
                self.actv[i] = 0
            self._set_sfrs()
            return
        # pulsing formation
        if fx[0x00]:
            r80 = self.r80
            load = False
            if signage != r80[0]:
                r80[0] = signage
                self.pulse_ptr = S_PULSE + (16 if signage == 0xFF else 0)
                self.st[0] = 0
                r80[1] = 0
                a = 0
                load = True
            else:
                self.st[0] = (self.st[0] + 1) & 0xFF
                if self.st[0] == 0x22:
                    self.st[0] = 0
                    r80[1] = (r80[1] + 1) & 0xFF
                    a = r80[1]
                    load = True
            if load:
                hl = self.pulse_ptr + 2 * a
                self.w4 = self.rw(hl)
                self.w6 = self.rw(hl + 0x20)
            self.w6 = (self.w6 + self.w4) & 0xFFFF
            h = self.w6 >> 8
            regs[1] = h
            regs[2] = rotr4(h)
            regs[5] = 0x0A
            self.r70[0] = 0
        for idx in self.ONE_SHOTS:
            self.r70[4] = idx
            if fx[idx]:
                fx[idx] = 0
                self.c_03F4()
            elif self.actv[idx]:
                self.c_044A()
        if fx[0x12]:
            self.r70[4] = 0x12
            self.c_04A2(fx)
        # capture beam
        if fx[0x05]:
            self.r70[4] = 5
            self.c_0375()
            self.r70[0x0E] += 1
            if self.r70[0x0E] >= 6:
                self.r70[0x0E] = 0
                v = self.r70[0x0C]
                self.r70[0x0C] = v - 1 if v >= 4 else 0x0C
            regs[0x0F] = self.r70[0x0C]
        else:
            self.actv[5] = 0
        if fx[0x06]:
            self.r70[4] = 6
            self.c_0375()
            self.r70[0x0F] += 1
            if self.r70[0x0F] == 0x1C:
                self.r70[0x0F] = 0
                self.r70[0x0D] = (self.r70[0x0D] + 1) & 0xFF
            self.r70[2] = self.r70[0x0D]
        else:
            self.actv[6] = 0
        for idx, kind in ((0x09, 0), (0x07, 1), (0x11, 0), (0x0D, 1), (0x0E, 1)):
            if fx[idx]:
                self.r70[4] = idx
                self.c_0375() if kind == 0 else self.c_04A2(fx)
            elif kind == 0:
                self.actv[idx] = 0
        if fx[0x0E]:
            regs[0x0A] = 9
            regs[0x0F] = 6
        for idx in (0x14, 0x15, 0x0A, 0x0B):
            if fx[idx]:
                self.r70[4] = idx
                self.c_04A2(fx)
        if fx[0x10]:
            self.r70[4] = 0x10
            self.c_0375()
        else:
            self.actv[0x10] = 0
        for idx in (0x0C, 0x16, 0x08):
            if fx[idx]:
                self.r70[4] = idx
                self.c_04A2(fx)
        self._set_sfrs()

    def _set_sfrs(self):
        self.sfr[:] = self.regs
        self.wave_sel = [self.r70[0], self.r70[1], self.r70[2]]

    # ------------------------------------------------------------------
    def _load_parms(self):
        snd = self.r70[4]
        p = S_PARMS + 3 * snd
        self.r70[5] = self.r(p)
        self.r70[6] = self.r(p + 1)
        self.r70[7] = self.r(p + 2)
        if snd == 0x0E:
            d = self.di[0x1C]
            if d == 0:
                self.r70[6] = 1
            elif d == 1 or self.di[0x1D] == 0:
                self.r70[6] = 2

    def _clear_range(self):
        i, n = self.r70[5], self.r70[6]
        for k in range(i, i + n):
            self.di[k & 0x3F] = 0
            self.st[k & 0x3F] = 0

    def _run_voices(self):
        while True:
            self.c_0550()
            self.r70[6] = (self.r70[6] - 1) & 0xFF
            if self.r70[6] == 0:
                break
            self.r70[5] += 1
            self.r70[7] += 1

    def _finished(self):
        if not self.r70[8]:
            return False
        self.r70[8] = 0
        self.actv[self.r70[4]] = 0
        return True

    def c_0375(self):
        self._load_parms()
        if not self.actv[self.r70[4]]:
            self.actv[self.r70[4]] = 1
            self._clear_range()
        self._run_voices()
        self._finished()

    def c_03F4(self):
        self.actv[self.r70[4]] = (self.actv[self.r70[4]] + 1) & 0xFF
        self._load_parms()
        self._clear_range()
        self._run_voices()
        self._finished()

    def c_044A(self):
        self._load_parms()
        self._run_voices()
        self._finished()

    def c_04A2(self, fx):
        self._load_parms()
        snd = self.r70[4]
        if not self.actv[snd]:
            self.actv[snd] = 1
            self._clear_range()
        self._run_voices()
        if not self._finished():
            return
        if snd == 0x08:
            fx[8] = (fx[8] - 1) & 0xFF
        elif snd == 0x0C:
            fx[0x0C] = (fx[0x0C] - 1) & 0xFF
            if fx[0x0C] == 0 or (fx[0x0C] & 1):
                fx[0x16] = 1
        elif snd == 0x14:
            fx[0x14] = 0
            fx[0x13] = 1
        else:
            fx[snd] = 0

    def c_0550(self):
        """Advance one voice of the current sound by one tick."""
        i = self.r70[5] & 0x3F
        self.st[i] = (self.st[i] + 1) & 0xFF
        p = self.rw(S_PTRS + 2 * i)
        h0, h1, h2 = self.r(p), self.r(p + 1), self.r(p + 2)
        q = p + 3 + self.di[i]
        d = self.r(q)
        v = self.r70[7]
        volreg = (5, 0x0A, 0x0F)[v] if v < 3 else 0x0F
        if d == 0xFF:
            self.regs[volreg] = 0
            self.r70[8] = 1
            return
        bc = self.rw(S_NDAT + 2 * (d & 0x0F)) >> (d >> 4)
        freg = (1, 6, 0x0B)[v] if v < 3 else 0x0B
        c, b = bc & 0xFF, bc >> 8
        self.regs[freg] = c
        self.regs[freg + 1] = rotr4(c)
        self.regs[freg + 2] = b
        self.regs[freg + 3] = rotr4(b)
        st = self.st[i]
        if d == 0x0C:
            vol = 0
        else:
            vol = None
            if h0 == 1 and st < 6:
                vol = st * 2
            elif h0 not in (0, 1) and st < 6:
                vol = (~st) & 0xFF
            if vol is None:
                if h1 == 0 or st < h1:
                    vol = 0x0A
                else:
                    a = st - h1
                    vol = 0 if a >= 0x0A else (0x0A - a)
        self.regs[volreg] = vol & 0xFF
        if v < 3:
            self.r70[v] = h2
        mult = self.r(S_MULT + self.r70[4])
        if ((mult * self.r(q + 1)) & 0xFF) != self.st[i]:
            return
        self.di[i] = (self.di[i] + 2) & 0xFF
        self.st[i] = 0

    # ------------------------------------------------------------------
    def voices(self):
        s = self.sfr
        f0 = (s[0] & 15) | (s[1] & 15) << 4 | (s[2] & 15) << 8 | (s[3] & 15) << 12 | (s[4] & 15) << 16
        f1 = (s[6] & 15) << 4 | (s[7] & 15) << 8 | (s[8] & 15) << 12 | (s[9] & 15) << 16
        f2 = (s[0x0B] & 15) << 4 | (s[0x0C] & 15) << 8 | (s[0x0D] & 15) << 12 | (s[0x0E] & 15) << 16
        return ((f0, s[5] & 15, self.wave_sel[0] & 7),
                (f1, s[0x0A] & 15, self.wave_sel[1] & 7),
                (f2, s[0x0F] & 15, self.wave_sel[2] & 7))

    def render(self, n, out):
        """Append n samples (signed ints) of the 3-voice WSG to list out."""
        step_scale = WSG_RATE / SAMPLE_RATE
        buf = [0] * n
        for vi, (f, vol, w) in enumerate(self.voices()):
            if not vol or not f:
                continue
            wave = self.waves[w]
            acc = self.acc[vi]
            step = int(f * step_scale)
            for k in range(n):
                acc = (acc + step) & 0xFFFFF
                buf[k] += wave[acc >> 15] * vol
            self.acc[vi] = acc
        out.extend(buf)


class ExplosionNoise:
    """Stand-in for the 54xx explosion generator (decaying filtered noise)."""

    def __init__(self):
        self.t = 0
        self.length = 0
        self.level = 0
        self.lp = 0.0
        self.rng = random.Random(54)

    def trigger(self, seconds=0.9, level=110.0):
        self.length = int(seconds * SAMPLE_RATE)
        self.t = 0
        self.level = level

    def mix(self, buf):
        if self.t >= self.length:
            return
        rnd = self.rng.random
        for k in range(len(buf)):
            if self.t >= self.length:
                break
            env = 1.0 - self.t / self.length
            self.lp += (rnd() * 2 - 1 - self.lp) * 0.25
            buf[k] += int(self.lp * self.level * env * env)
            self.t += 1


class Bang54:
    """Plays the explosion rendered by the real 54xx firmware (see n54.py)."""
    VOLTS_TO_UNITS = 450      # board volts -> this mixer's units (matches MAME's balance)

    def __init__(self, samples):
        self.samples = [v * self.VOLTS_TO_UNITS for v in samples]
        self.pos = len(self.samples)

    def trigger(self, *a, **k):
        self.pos = 0

    def mix(self, buf):
        s, p = self.samples, self.pos
        n = min(len(buf), len(s) - p)
        for k in range(n):
            buf[k] += int(s[p + k])
        self.pos = p + max(n, 0)


def load_explosion_wav(path):
    """Read a local, isolated 48 kHz mono 16-bit PCM explosion recording."""
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (SAMPLE_RATE, 1, 2, "NONE"):
            raise ValueError("expected 48000 Hz mono 16-bit PCM WAV")
        n = wav.getnframes()
        if not 0 < n <= SAMPLE_RATE * 10:
            raise ValueError("expected an isolated explosion of at most 10 seconds")
        data = wav.readframes(n)
        if len(data) != n * 2:
            raise ValueError("truncated WAV")
    samples = struct.unpack(f"<{n}h", data)
    if not any(samples):
        raise ValueError("WAV contains only silence")
    return samples


class RecordedExplosion:
    """Mix original PCM at unity gain after the existing waveform gain stage."""
    def __init__(self, samples):
        self.samples = samples
        self.pos = len(samples)

    def trigger(self):
        self.pos = 0

    def mix(self, buf):
        n = min(len(buf), len(self.samples) - self.pos)
        for k in range(n):
            buf[k] += self.samples[self.pos + k]
        self.pos += n
