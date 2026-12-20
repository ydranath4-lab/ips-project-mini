"""Pure-Python QR Code SVG generator (ISO/IEC 18004 Byte mode, ECC Level M, Versions 1-6)."""

from __future__ import annotations

import html

# QR Version 1..6 capacities & EC blocks for Error Correction Level M
# (version, size, data_codewords, ec_per_block, num_blocks, align_coords)
_VERSION_SPEC = [
    (1, 21, 16, 10, 1, []),
    (2, 25, 28, 16, 1, [6, 18]),
    (3, 29, 44, 26, 1, [6, 22]),
    (4, 33, 64, 18, 2, [6, 26]),
    (5, 37, 86, 24, 2, [6, 30]),
    (6, 41, 108, 16, 4, [6, 34]),
]

# Precompute GF(256) log/exp tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, factor)
        poly = next_poly
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _encode_data_codewords(payload: bytes, data_cw_count: int) -> list[int]:
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Byte mode = 0100, char count = 8 bits for versions 1-9
    push(0b0100, 4)
    push(len(payload), 8)
    for b in payload:
        push(b, 8)

    capacity_bits = data_cw_count * 8
    terminator = min(4, capacity_bits - len(bits))
    push(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = [
        sum(bits[i + j] << (7 - j) for j in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(codewords) < data_cw_count:
        codewords.append(pad_bytes[idx % 2])
        idx += 1
    return codewords


def _interleave_blocks(data_cw: list[int], ec_len: int, num_blocks: int) -> list[int]:
    block_size = len(data_cw) // num_blocks
    data_blocks = [
        data_cw[i * block_size : (i + 1) * block_size]
        for i in range(num_blocks)
    ]
    ec_blocks = [_rs_remainder(blk, ec_len) for blk in data_blocks]

    out: list[int] = []
    for col in range(block_size):
        for blk in data_blocks:
            out.append(blk[col])
    for col in range(ec_len):
        for blk in ec_blocks:
            out.append(blk[col])
    return out


def _place_finder(grid: list[list[int | None]], reserved: list[list[bool]], r0: int, c0: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                if dr in (-1, 7) or dc in (-1, 7):
                    grid[r][c] = 0
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    grid[r][c] = 1
                else:
                    grid[r][c] = 0
                reserved[r][c] = True


def _place_alignment(grid: list[list[int | None]], reserved: list[list[bool]], r0: int, c0: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = r0 + dr, c0 + dc
            grid[r][c] = 1 if (max(abs(dr), abs(dc)) in (0, 2)) else 0
            reserved[r][c] = True


def _format_bits(mask: int) -> int:
    # ECC Level M = 0b00
    d = (0b00 << 3) | mask
    rem = d << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((d << 10) | rem) ^ 0x5412


def _apply_format_info(grid: list[list[int | None]], mask: int) -> None:
    size = len(grid)
    fmt = _format_bits(mask)
    for i in range(15):
        bit = (fmt >> i) & 1
        # Vertical / horizontal copy 1 (top-left)
        if i < 6:
            grid[i][8] = bit
        elif i < 8:
            grid[i + 1][8] = bit
        else:
            grid[size - 15 + i][8] = bit

        if i < 8:
            grid[8][size - 1 - i] = bit
        elif i < 9:
            grid[8][15 - i] = bit
        else:
            grid[8][14 - i] = bit


def _build_matrix(text: str) -> list[list[int]]:
    payload = text.encode("utf-8")
    spec = None
    for cand in _VERSION_SPEC:
        # 2 bytes header overhead (4-bit mode + 8-bit count + 4-bit terminator)
        if len(payload) + 2 <= cand[2]:
            spec = cand
            break
    if spec is None:
        # Truncate safely if unexpectedly long
        spec = _VERSION_SPEC[-1]
        payload = payload[: spec[2] - 2]

    version, size, data_cw_count, ec_len, num_blocks, align_coords = spec
    data_cw = _encode_data_codewords(payload, data_cw_count)
    all_cw = _interleave_blocks(data_cw, ec_len, num_blocks)

    bitstream: list[int] = []
    for cw in all_cw:
        for shift in range(7, -1, -1):
            bitstream.append((cw >> shift) & 1)

    grid: list[list[int | None]] = [[None] * size for _ in range(size)]
    reserved: list[list[bool]] = [[False] * size for _ in range(size)]

    _place_finder(grid, reserved, 0, 0)
    _place_finder(grid, reserved, 0, size - 7)
    _place_finder(grid, reserved, size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        if not reserved[6][i]:
            grid[6][i] = val
            reserved[6][i] = True
        if not reserved[i][6]:
            grid[i][6] = val
            reserved[i][6] = True

    # Alignment patterns
    for r in align_coords:
        for c in align_coords:
            if not reserved[r][c]:
                _place_alignment(grid, reserved, r, c)

    # Dark module
    grid[4 * version + 9][8] = 1
    reserved[4 * version + 9][8] = True

    # Reserve format info strips
    for i in range(9):
        if not reserved[8][i]:
            reserved[8][i] = True
        if not reserved[i][8]:
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        if i < 7:
            reserved[size - 1 - i][8] = True

    # Place data bits in zig-zag columns
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for row in row_range:
            for dc in (0, -1):
                c = col + dc
                if not reserved[row][c]:
                    bit = bitstream[bit_idx] if bit_idx < len(bitstream) else 0
                    bit_idx += 1
                    grid[row][c] = bit
        col -= 2
        upward = not upward

    # Pick best mask (0..7) using penalty score (run lengths + 2x2 blocks)
    best_grid: list[list[int]] = []
    best_score = 10**9
    mask_funcs = [
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: (r // 2 + c // 3) % 2 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
        lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
    ]

    for mask_id, fn in enumerate(mask_funcs):
        cand_grid: list[list[int | None]] = [list(row) for row in grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and fn(r, c):
                    cand_grid[r][c] = (cand_grid[r][c] or 0) ^ 1
        _apply_format_info(cand_grid, mask_id)
        final_cand = [[int(v or 0) for v in row] for row in cand_grid]

        score = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if final_cand[r][c] == final_cand[r][c - 1]:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
            if run >= 5:
                score += run - 2
        for c in range(size):
            run = 1
            for r in range(1, size):
                if final_cand[r][c] == final_cand[r - 1][c]:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run = 1
            if run >= 5:
                score += run - 2
        for r in range(size - 1):
            for c in range(size - 1):
                s = final_cand[r][c] + final_cand[r + 1][c] + final_cand[r][c + 1] + final_cand[r + 1][c + 1]
                if s in (0, 4):
                    score += 3

        if score < best_score:
            best_score = score
            best_grid = final_cand

    return best_grid


def generate_qr_svg(text: str, module_px: int = 6, border: int = 3) -> str:
    """Render a crisp standalone SVG QR code for the given payload string."""
    matrix = _build_matrix(text)
    size = len(matrix)
    total_modules = size + border * 2
    dim = total_modules * module_px

    rects = []
    for r, row in enumerate(matrix):
        for c, val in enumerate(row):
            if val:
                x = (c + border) * module_px
                y = (r + border) * module_px
                rects.append(f'<rect x="{x}" y="{y}" width="{module_px}" height="{module_px}"/>')

    safe_title = html.escape(text)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" role="img" aria-label="UPI QR Code for {safe_title}">'
        f'<rect width="100%" height="100%" fill="#FFFFFF"/>'
        f'<g fill="#0F172A">{"".join(rects)}</g>'
        f"</svg>"
    )
