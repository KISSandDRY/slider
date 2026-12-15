"""Pure-Python QR Code encoder (ISO/IEC 18004, Versions 1-9 Byte mode) for zero-dependency terminal QR display."""

from __future__ import annotations

from dataclasses import dataclass

# GF(256) with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_EXP[_i + 255] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = data + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], factor)
    return rem[len(data) :]


@dataclass(frozen=True, slots=True)
class _VersionSpec:
    version: int
    total_data_codewords: int
    ec_per_block: int
    group1: tuple[int, int]  # (block_count, data_codewords_per_block)
    group2: tuple[int, int] | None = None
    remainder_bits: int = 0


# ECC Level M (15% recovery) specs for Versions 1..9
_SPECS_M: tuple[_VersionSpec, ...] = (
    _VersionSpec(1, 16, 10, (1, 16), remainder_bits=0),
    _VersionSpec(2, 28, 16, (1, 28), remainder_bits=7),
    _VersionSpec(3, 44, 26, (1, 44), remainder_bits=7),
    _VersionSpec(4, 64, 18, (2, 32), remainder_bits=7),
    _VersionSpec(5, 86, 24, (2, 43), remainder_bits=7),
    _VersionSpec(6, 108, 16, (4, 27), remainder_bits=7),
    _VersionSpec(7, 124, 18, (4, 31), remainder_bits=0),
    _VersionSpec(8, 154, 22, (2, 38), (2, 39), remainder_bits=0),
    _VersionSpec(9, 182, 22, (3, 36), (2, 37), remainder_bits=0),
)

# ECC Level L (7% recovery) fallback for longer payloads (up to 230 bytes)
_SPECS_L: tuple[_VersionSpec, ...] = (
    _VersionSpec(1, 19, 7, (1, 19), remainder_bits=0),
    _VersionSpec(2, 34, 10, (1, 34), remainder_bits=7),
    _VersionSpec(3, 55, 15, (1, 55), remainder_bits=7),
    _VersionSpec(4, 80, 20, (1, 80), remainder_bits=7),
    _VersionSpec(5, 108, 26, (1, 108), remainder_bits=7),
    _VersionSpec(6, 136, 18, (2, 68), remainder_bits=7),
    _VersionSpec(7, 156, 20, (2, 78), remainder_bits=0),
    _VersionSpec(8, 194, 24, (2, 97), remainder_bits=0),
    _VersionSpec(9, 232, 30, (2, 116), remainder_bits=0),
)

_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
}


def _select_spec(payload_len: int) -> tuple[_VersionSpec, int]:
    """Select the smallest QR version (1..9), preferring ECC Level M then L."""
    needed_bytes = payload_len + 2  # 4-bit mode + 8-bit count + >=4-bit terminator -> ceil((12+8n)/8)
    for spec in _SPECS_M:
        if spec.total_data_codewords >= needed_bytes:
            return spec, 0b00  # Level M
    for spec in _SPECS_L:
        if spec.total_data_codewords >= needed_bytes:
            return spec, 0b01  # Level L
    raise ValueError(f"Payload too long ({payload_len} bytes) for built-in QR encoder (max 230 bytes).")


def _encode_codewords(payload: bytes, spec: _VersionSpec) -> list[int]:
    bits: list[int] = []

    def _append_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _append_bits(0b0100, 4)  # Byte mode
    _append_bits(len(payload), 8)
    for byte in payload:
        _append_bits(byte, 8)

    cap_bits = spec.total_data_codewords * 8
    terminator = min(4, cap_bits - len(bits))
    bits.extend([0] * terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    data = [int("".join(str(b) for b in bits[i : i + 8]), 2) for i in range(0, len(bits), 8)]
    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(data) < spec.total_data_codewords:
        data.append(pad_bytes[idx % 2])
        idx += 1

    blocks_data: list[list[int]] = []
    blocks_ec: list[list[int]] = []
    pos = 0
    groups = (spec.group1,) if spec.group2 is None else (spec.group1, spec.group2)
    for count, block_len in groups:
        for _ in range(count):
            block = data[pos : pos + block_len]
            pos += block_len
            blocks_data.append(block)
            blocks_ec.append(_rs_remainder(block, spec.ec_per_block))

    interleaved: list[int] = []
    max_data_len = max(len(b) for b in blocks_data)
    for col in range(max_data_len):
        for block in blocks_data:
            if col < len(block):
                interleaved.append(block[col])
    for col in range(spec.ec_per_block):
        for ec in blocks_ec:
            interleaved.append(ec[col])
    return interleaved


def _format_bits(level_bits: int, mask: int) -> int:
    data = (level_bits << 3) | mask
    rem = data << 10
    for shift in range(14, 9, -1):
        if rem & (1 << shift):
            rem ^= 0x537 << (shift - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for shift in range(17, 11, -1):
        if rem & (1 << shift):
            rem ^= 0x1F25 << (shift - 12)
    return (version << 12) | rem


def _build_base_matrix(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: bool) -> None:
        modules[r][c] = val
        is_func[r][c] = True

    def _draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(r, c, in_outer and (on_border or in_center))

    _draw_finder(0, 0)
    _draw_finder(0, size - 7)
    _draw_finder(size - 7, 0)

    for i in range(8, size - 8):
        _set_func(6, i, i % 2 == 0)
        _set_func(i, 6, i % 2 == 0)

    centers = _ALIGNMENT_CENTERS[version]
    for r_c in centers:
        for c_c in centers:
            # Skip only the three corners occupied by finder patterns.
            if (
                (r_c <= 8 and c_c <= 8)
                or (r_c <= 8 and c_c >= size - 9)
                or (r_c >= size - 9 and c_c <= 8)
            ):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    _set_func(r_c + dr, c_c + dc, max(abs(dr), abs(dc)) != 1)

    # Dark module & reserved format/version areas
    _set_func(size - 8, 8, True)
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = True
        is_func[size - 1 - i][8] = True

    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    return modules, is_func


def _place_codewords(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    codewords: list[int],
    remainder_bits: int,
) -> None:
    size = len(modules)
    bitstream: list[bool] = []
    for byte in codewords:
        for shift in range(7, -1, -1):
            bitstream.append(bool((byte >> shift) & 1))
    bitstream.extend([False] * remainder_bits)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    modules[r][c] = bitstream[bit_idx] if bit_idx < len(bitstream) else False
                    bit_idx += 1
        upward = not upward
        col -= 2


def _apply_mask_and_format(
    base: list[list[bool]],
    is_func: list[list[bool]],
    level_bits: int,
    mask: int,
) -> list[list[bool]]:
    size = len(base)
    out = [row[:] for row in base]
    for r in range(size):
        for c in range(size):
            if is_func[r][c]:
                continue
            invert = False
            if mask == 0:
                invert = (r + c) % 2 == 0
            elif mask == 1:
                invert = r % 2 == 0
            elif mask == 2:
                invert = c % 3 == 0
            elif mask == 3:
                invert = (r + c) % 3 == 0
            elif mask == 4:
                invert = ((r // 2) + (c // 3)) % 2 == 0
            elif mask == 5:
                invert = ((r * c) % 2) + ((r * c) % 3) == 0
            elif mask == 6:
                invert = (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
            elif mask == 7:
                invert = (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
            if invert:
                out[r][c] = not out[r][c]

    fbits = _format_bits(level_bits, mask)
    for i in range(6):
        out[8][i] = bool((fbits >> i) & 1)
    out[8][7] = bool((fbits >> 6) & 1)
    out[8][8] = bool((fbits >> 7) & 1)
    out[7][8] = bool((fbits >> 8) & 1)
    for i in range(9, 15):
        out[14 - i][8] = bool((fbits >> i) & 1)

    for i in range(8):
        out[8][size - 1 - i] = bool((fbits >> i) & 1)
    for i in range(8, 15):
        out[size - 15 + i][8] = bool((fbits >> i) & 1)
    return out


def _penalty_score(matrix: list[list[bool]]) -> int:
    size = len(matrix)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in row/col
    for is_row in (True, False):
        for i in range(size):
            run_len = 1
            prev = matrix[i][0] if is_row else matrix[0][i]
            for j in range(1, size):
                cur = matrix[i][j] if is_row else matrix[j][i]
                if cur == prev:
                    run_len += 1
                else:
                    if run_len >= 5:
                        score += run_len - 2
                    prev = cur
                    run_len = 1
            if run_len >= 5:
                score += run_len - 2

    # Rule 2: 2x2 same-color blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like patterns 10111010000 or 00001011101
    p1 = (True, False, True, True, True, False, True, False, False, False, False)
    p2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = tuple(matrix[r])
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg in (p1, p2):
                score += 40
    for c in range(size):
        col = tuple(matrix[r][c] for r in range(size))
        for r in range(size - 10):
            seg = col[r : r + 11]
            if seg in (p1, p2):
                score += 40

    # Rule 4: dark module balance
    dark = sum(1 for row in matrix for cell in row if cell)
    total = size * size
    percent = (dark * 100) // total
    prev_mult = abs(percent - (percent % 5) - 50) // 5
    next_mult = abs(percent + (5 - (percent % 5)) - 50) // 5
    score += min(prev_mult, next_mult) * 10
    return score


def encode_qr_matrix(text: str) -> list[list[bool]]:
    """Encode *text* into a boolean QR module matrix (True = dark module)."""
    payload = text.encode("utf-8")
    spec, level_bits = _select_spec(len(payload))
    codewords = _encode_codewords(payload, spec)
    base, is_func = _build_base_matrix(spec.version)
    _place_codewords(base, is_func, codewords, spec.remainder_bits)

    best_matrix: list[list[bool]] | None = None
    best_score = 10**9
    for mask in range(8):
        candidate = _apply_mask_and_format(base, is_func, level_bits, mask)
        penalty = _penalty_score(candidate)
        if penalty < best_score:
            best_score = penalty
            best_matrix = candidate
    assert best_matrix is not None
    return best_matrix


def format_qr_terminal(
    matrix: list[list[bool]],
    *,
    border: int = 1,
    unicode_blocks: bool = True,
) -> str:
    """Render a QR boolean matrix for terminal output (dark modules inverted for dark/light screens)."""
    size = len(matrix)
    padded_size = size + 2 * border
    padded = [[False] * padded_size for _ in range(padded_size)]
    for r in range(size):
        for c in range(size):
            padded[r + border][c + border] = matrix[r][c]

    if not unicode_blocks:
        # White quiet-zone/light modules rendered as '##', dark modules as '  ' (standard dark-bg terminal)
        return "\n".join("".join("  " if cell else "##" for cell in row) for row in padded)

    lines: list[str] = []
    # Pair two rows per character using half-blocks; light=white block so dark terminals scan cleanly.
    for r in range(0, padded_size, 2):
        chars: list[str] = []
        for c in range(padded_size):
            top_light = not padded[r][c]
            bot_light = (not padded[r + 1][c]) if (r + 1 < padded_size) else True
            if top_light and bot_light:
                chars.append("█")
            elif top_light and not bot_light:
                chars.append("▀")
            elif not top_light and bot_light:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)


def format_qr_svg(
    matrix: list[list[bool]],
    *,
    border: int = 2,
    fg: str = "#111827",
    bg: str = "#ffffff",
) -> str:
    """Render a QR boolean matrix as a compact crisp-edges inline SVG document."""
    size = len(matrix)
    padded_size = size + 2 * border
    paths: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < size:
            if row[c]:
                start = c
                while c < size and row[c]:
                    c += 1
                width = c - start
                paths.append(f"M{start + border} {r + border}h{width}v1h-{width}z")
            else:
                c += 1
    d_attr = "".join(paths)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {padded_size} {padded_size}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="{padded_size}" height="{padded_size}" fill="{bg}"/>'
        f'<path fill="{fg}" d="{d_attr}"/>'
        "</svg>"
    )
