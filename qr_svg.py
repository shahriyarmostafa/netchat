"""Pure-Python ISO-18004 QR Code SVG generator (Versions 1-6, Byte mode, ECC L)."""

from __future__ import annotations

from html import escape

# (version, size, data_codewords, ecc_per_block, num_blocks, alignment_centers)
_VERSION_SPECS = [
    (1, 21, 19, 7, 1, []),
    (2, 25, 34, 10, 1, [6, 18]),
    (3, 29, 55, 15, 1, [6, 22]),
    (4, 33, 80, 20, 1, [6, 26]),
    (5, 37, 108, 26, 1, [6, 30]),
    (6, 41, 136, 18, 2, [6, 34]),
]

# Format bits for ECC Level L (01) + Mask 0 (000): 111011111000100
_FORMAT_BITS_L_M0 = [1, 1, 1, 0, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0]

# GF(256) with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_val = 1
for _i in range(255):
    _GF_EXP[_i] = _val
    _GF_EXP[_i + 255] = _val
    _GF_LOG[_val] = _i
    _val <<= 1
    if _val & 0x100:
        _val ^= 0x11D


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, factor)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    buf = list(data) + [0] * ecc_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _encode_bytes(payload: bytes) -> tuple[int, int, list[int], list[int]]:
    chosen = None
    for spec in _VERSION_SPECS:
        # 4-bit mode + 8-bit char count = 12 bits -> max bytes = data_codewords - 2
        if len(payload) <= spec[2] - 2:
            chosen = spec
            break
    if chosen is None:
        raise ValueError("QR payload exceeds 134 bytes (Version 6 Level L max).")

    version, size, data_cw, ecc_len, num_blocks, align = chosen
    bits: list[int] = [0, 1, 0, 0]  # Byte mode (0100)
    for shift in range(7, -1, -1):
        bits.append((len(payload) >> shift) & 1)
    for byte in payload:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)

    total_data_bits = data_cw * 8
    term_len = min(4, total_data_bits - len(bits))
    bits.extend([0] * term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i : i + 8]:
            val = (val << 1) | b
        codewords.append(val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < data_cw:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    block_size = data_cw // num_blocks
    data_blocks = [
        codewords[i * block_size : (i + 1) * block_size] for i in range(num_blocks)
    ]
    ecc_blocks = [_rs_remainder(blk, ecc_len) for blk in data_blocks]

    interleaved: list[int] = []
    for col in range(block_size):
        for blk in data_blocks:
            interleaved.append(blk[col])
    for col in range(ecc_len):
        for blk in ecc_blocks:
            interleaved.append(blk[col])

    return version, size, align, interleaved


def _build_matrix(text: str) -> list[list[int]]:
    payload = text.encode("utf-8")
    version, size, align, codewords = _encode_bytes(payload)

    matrix = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_mod(r: int, c: int, dark: int) -> None:
        matrix[r][c] = dark
        reserved[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = top + r, left + c
                if not (0 <= rr < size and 0 <= cc < size):
                    continue
                if 0 <= r <= 6 and 0 <= c <= 6:
                    is_dark = (
                        r in (0, 6)
                        or c in (0, 6)
                        or (2 <= r <= 4 and 2 <= c <= 4)
                    )
                    set_mod(rr, cc, 1 if is_dark else 0)
                else:
                    set_mod(rr, cc, 0)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    for r in align:
        for c in align:
            if (r == 6 and c == 6) or (r == 6 and c == size - 7) or (r == size - 7 and c == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    is_dark = max(abs(dr), abs(dc)) != 1
                    set_mod(r + dr, c + dc, 1 if is_dark else 0)

    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        set_mod(6, i, val)
        set_mod(i, 6, val)

    set_mod(4 * version + 9, 8, 1)

    # Reserve format info cells and write Format L + Mask 0 directly
    fmt = _FORMAT_BITS_L_M0
    top_left_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    split_coords = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for bit, (r, c) in zip(fmt, top_left_coords):
        set_mod(r, c, bit)
    for bit, (r, c) in zip(fmt, split_coords):
        set_mod(r, c, bit)

    # Place data bits in upward/downward 2-column zig-zag
    bit_stream: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)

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
                if not reserved[r][c]:
                    bit = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
                    # Mask 0: (r + c) % 2 == 0
                    if (r + c) % 2 == 0:
                        bit ^= 1
                    matrix[r][c] = bit
        upward = not upward
        col -= 2

    return matrix


def make_qr_svg(text: str, module_size: int = 5, quiet_zone: int = 4) -> str:
    """Render text as a self-contained, scannable QR Code SVG string."""
    matrix = _build_matrix(text)
    dim = len(matrix)
    total = (dim + quiet_zone * 2) * module_size
    rects = []
    for r, row in enumerate(matrix):
        for c, cell in enumerate(row):
            if cell:
                x = (c + quiet_zone) * module_size
                y = (r + quiet_zone) * module_size
                rects.append(f'<rect x="{x}" y="{y}" width="{module_size}" height="{module_size}"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{total}" height="{total}" shape-rendering="crispEdges" role="img" '
        f'aria-label="QR code for {escape(text)}">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<g fill="#0f1013">{"".join(rects)}</g>'
        f"</svg>"
    )
