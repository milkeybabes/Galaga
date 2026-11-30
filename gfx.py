"""Render standalone decoded pixel assets in arcade orientation."""
from game_data import PALETTE, SPRITE_LOOKUP, CHAR_LOOKUP, SPRITE_PIXELS, CHAR_PIXELS

STAR_COLOURS = []
_m = (0x00, 0x47, 0x97, 0xDE)
for _i in range(64):
    STAR_COLOURS.append((_m[_i & 3], _m[(_i >> 2) & 3], (0,81,174,255)[(_i >> 4) & 3]))


def _rotate_cw(rows):
    """Hardware orientation -> upright screen (ROT90: clockwise)."""
    h = len(rows)
    w = len(rows[0])
    # screen pixel (sx, sy) = hw (hx=sy, hy=h-1-sx)
    return [[rows[h - 1 - sx][sy] for sx in range(h)] for sy in range(w)]


class Gfx:
    def __init__(self):
        self.pal = [(r, g, {0: 0, 71: 81, 151: 174, 222: 255}[b]) for r, g, b in PALETTE]
        self.spr_lut = SPRITE_LOOKUP
        self.chr_lut = CHAR_LOOKUP
        self.spr_pens = [[list(map(int, t[i:i+16])) for i in range(0,256,16)] for t in SPRITE_PIXELS]
        self.chr_pens = [[list(map(int, t[i:i+8])) for i in range(0,64,8)] for t in CHAR_PIXELS]
        self._spr_cache = {}
        self._chr_cache = {}

    # ------------------------------------------------------------------
    def sprite(self, code, color, flipx, flipy, sizex, sizey):
        """Composite sprite (with doubling) -> (w, h, rgba) upright."""
        key = (code, color, flipx, flipy, sizex, sizey)
        img = self._spr_cache.get(key)
        if img is not None:
            return img
        gfx_offs = ((0, 1), (2, 3))
        hw_w, hw_h = 16 * (sizex + 1), 16 * (sizey + 1)
        rows = [[None] * hw_w for _ in range(hw_h)]
        for ty in range(sizey + 1):
            for tx in range(sizex + 1):
                c = (code + gfx_offs[ty ^ (sizey * flipy)][tx ^ (sizex * flipx)]) & 0x7F
                pens = self.spr_pens[c]
                for y in range(16):
                    sy = 15 - y if flipy else y
                    for x in range(16):
                        sx = 15 - x if flipx else x
                        rows[ty * 16 + y][tx * 16 + x] = pens[sy][sx]
        up = _rotate_cw(rows)
        buf = bytearray()
        base = (color & 0x3F) * 4
        for row in up:
            for pen in row:
                idx = self.spr_lut[base + pen]
                if idx == 0x0F:
                    buf += b"\0\0\0\0"
                else:
                    r, g, b = self.pal[idx]
                    buf += bytes((r, g, b, 255))
        img = (len(up[0]), len(up), bytes(buf))
        self._spr_cache[key] = img
        return img

    def char(self, code, color):
        key = (code, color)
        img = self._chr_cache.get(key)
        if img is not None:
            return img
        up = _rotate_cw(self.chr_pens[code & 0xFF])
        buf = bytearray()
        base = (color & 0x3F) * 4
        for row in up:
            for pen in row:
                idx = self.chr_lut[base + pen]
                if idx == 0x1F:
                    buf += b"\0\0\0\0"
                else:
                    r, g, b = self.pal[idx]
                    buf += bytes((r, g, b, 255))
        img = (8, 8, bytes(buf))
        self._chr_cache[key] = img
        return img


def sprite_draw_list(eng):
    """Translate the engine's sprite registers into upright screen blits.

    Mirrors MAME galaga_state::draw_sprites. Returns a list of
    (code, color, flipx, flipy, sizex, sizey, screen_x, screen_y).
    """
    out = []
    code_r, posn_r, ctrl_r = eng.scode, eng.sposn, eng.sctrl
    for offs in range(0, 0x80, 2):
        x = posn_r[offs]
        ylo = posn_r[offs + 1]
        if x == 0 and ylo == 0:
            continue
        code = code_r[offs] & 0x7F
        color = code_r[offs + 1] & 0x3F
        c0 = ctrl_r[offs]
        flipx = c0 & 1
        flipy = (c0 >> 1) & 1
        sizex = (c0 >> 2) & 1
        sizey = (c0 >> 3) & 1
        hx = ylo - 40 + 0x100 * (ctrl_r[offs + 1] & 3)
        hy = ((256 - x + 1 - 16 * sizey) & 0xFF) - 32
        # ROT90: screen_x = 223 - hw_y, screen_y = hw_x
        sx = 224 - hy - 16 * (sizey + 1)
        sy = hx
        if sy > 288 or sy < -32 or sx > 224 or sx < -32:
            continue
        out.append((code, color, flipx, flipy, sizex, sizey, sx, sy))
    return out


def stage_tokens(stage):
    """c_new_level_tokens / c_build_token_2: (column, top tile, palette).

    Tokens are right-aligned, with larger denominations first. Each column
    contains two 8x8 character tiles; the palette follows the Z80 mask.
    """
    fifties, remainder = divmod(stage, 50)
    tens, ones = divmod(remainder, 10)
    codes = [0x46, 0x48] * fifties
    if tens == 4:
        codes += [0x42, 0x44, 0x3a, 0x3c]
    elif tens:
        base = 0x36 + 4 * tens
        codes += [base, base + 2]
    if ones >= 5:
        codes.append(0x38)
        ones -= 5
    codes += [0x36] * ones
    return [(28 - len(codes) + i, code, 1 if (code + 2) & 0x0c == 8 else 2)
            for i, code in enumerate(codes)]
