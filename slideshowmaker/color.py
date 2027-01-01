"""Color handling: one standard for every clip, and HDR video made SDR.

Photos are decoded as BT.601 and HD video as BT.709, and the finished file can
only declare one of them, so everything is converted to BT.709. HDR clips (the
iPhone default) are mapped to SDR with a 3D lookup table: lut3d exists in every
ffmpeg build, unlike zscale, and needs no GPU, unlike libplacebo.
"""

from __future__ import annotations

import math

# One of these ends every clip's filter chain. Both label the result BT.709
# limited range; TO_BT709 converts to it first, which costs a pass per frame.
AS_BT709 = ("format=yuv420p,"
            "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709")
TO_BT709 = f"scale=out_color_matrix=bt709:out_range=tv,{AS_BT709}"

HDR_TRANSFERS = {"arib-std-b67": "hlg", "smpte2084": "pq"}

_WHITE = 203.0      # nits of ordinary white in HDR video (ITU-R BT.2408)
_PEAK  = 1000.0     # nits of the brightest highlight kept distinct
_KNEE  = 0.8        # SDR level above which highlights are compressed


def _hlg_nits(rgb: tuple[float, ...]) -> list[float]:
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    e = [v * v / 3 if v <= 0.5 else (math.exp((v - c) / a) + b) / 12 for v in rgb]
    luma = 0.2627 * e[0] + 0.6780 * e[1] + 0.0593 * e[2]
    return [_PEAK * luma ** 0.2 * v for v in e]


def _pq_nits(rgb: tuple[float, ...]) -> list[float]:
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    out = []
    for v in rgb:
        p = v ** (1 / m2)
        out.append(10000 * (max(p - c1, 0) / (c2 - c3 * p)) ** (1 / m1))
    return out


def hdr_to_sdr(rgb: tuple[float, ...], kind: str) -> tuple[float, ...]:
    """Map one BT.2020 HDR color (0-1 signal values) to BT.709 SDR."""
    r, g, b = (n / _WHITE for n in (_hlg_nits if kind == "hlg" else _pq_nits)(rgb))
    lin = [max(0.0, v) for v in (
        1.660491 * r - 0.587641 * g - 0.072850 * b,
        -0.124550 * r + 1.132900 * g - 0.008349 * b,
        -0.018151 * r - 0.100579 * g + 1.118730 * b,
    )]
    # Leave ordinary tones alone and roll highlights off smoothly to white.
    # Scaling all three channels together keeps the hue.
    top = max(lin)
    if top > _KNEE:
        x     = (top - _KNEE) / (1 - _KNEE)
        limit = (_PEAK / _WHITE - _KNEE) / (1 - _KNEE)
        new   = _KNEE + (1 - _KNEE) * min(1.0, x * (1 + x / limit ** 2) / (1 + x))
        lin   = [v * new / top for v in lin]
    return tuple(min(1.0, v) ** (1 / 2.2) for v in lin)


def write_hdr_lut(path: str, kind: str, size: int = 33) -> None:
    """Write hdr_to_sdr as a .cube file for ffmpeg's lut3d filter."""
    step = [i / (size - 1) for i in range(size)]
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(f"LUT_3D_SIZE {size}\n")
        for b in step:
            for g in step:
                for r in step:
                    f.write("{:.6f} {:.6f} {:.6f}\n".format(*hdr_to_sdr((r, g, b), kind)))
