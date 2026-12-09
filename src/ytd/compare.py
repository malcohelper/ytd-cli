"""So sánh 2 bản của cùng một bài: tìm bản tương ứng, căn thời gian, null test.

Null test: căn 2 bản cho khớp từng mẫu rồi trừ cho nhau trong dải tần cả hai cùng có.
Phần còn lại càng nhỏ thì hai bản càng giống nhau ở dải đó (−100 dB = giống hệt).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ytd import analyze, enhance

SR = enhance.SR


def counterpart(path: Path) -> Path | None:
    """Bản gốc ↔ bản "[upscaled].flac" (hoặc tên cũ "[AI upscaled].flac") nằm cùng thư mục."""
    base = enhance.upscaled_base(path.stem)
    if base is not None:
        cands = sorted(p for p in path.parent.iterdir()
                       if p.stem == base and p.suffix.lower() in analyze.AUDIO_EXTS and p != path)
        return cands[0] if cands else None
    for suf in (enhance.SUFFIX, *enhance.OLD_SUFFIXES):
        cand = path.with_name(f"{path.stem}{suf}.flac")
        if cand.exists():
            return cand
    return None


def load(path: Path) -> np.ndarray:
    """Decode → float32 [mẫu, 2] @ 48 kHz (mono thì nhân đôi kênh)."""
    x = enhance.decode48(path).T
    return np.repeat(x, 2, axis=1) if x.shape[1] == 1 else np.ascontiguousarray(x)


def find_lag(a: np.ndarray, b: np.ndarray, max_lag: int = SR) -> tuple[int, float]:
    """Tìm k để b[n + k] ≈ a[n] (k > 0: b trễ hơn a). Trả về (k, hệ số tương quan 0..1)."""
    n = min(len(a), len(b))
    seg = min(20 * SR, n - 2 * max_lag)
    if seg < SR:
        seg, max_lag = n // 2, n // 4
    if seg <= 0:
        return 0, 0.0
    start = max_lag + max(0, (n - 2 * max_lag - seg) // 2)  # lấy giữa bài, tránh đoạn im lặng đầu
    x = a[start:start + seg]
    y = b[start - max_lag:start + seg + max_lag]
    size = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    corr = np.fft.irfft(np.conj(np.fft.rfft(x, size)) * np.fft.rfft(y, size), size)[: 2 * max_lag + 1]
    best = int(np.argmax(corr))
    k = best - max_lag
    yy = y[best:best + seg]
    denom = np.sqrt(np.dot(x, x) * np.dot(yy, yy))
    return k, float(corr[best] / denom) if denom > 0 else 0.0


def align(b: np.ndarray, k: int) -> np.ndarray:
    """Dịch b theo kết quả find_lag để cùng chỉ số = cùng thời điểm với a."""
    if k > 0:
        return b[k:]
    if k < 0:
        return np.concatenate([np.zeros((-k, *b.shape[1:]), b.dtype), b])
    return b


@dataclass
class Match:
    lag: int = 0  # mẫu @ 48 kHz, b trễ hơn a
    corr: float = 0.0
    band_hz: float | None = None  # null test trong dải 0 → band_hz
    residual_db: float | None = None  # phần khác nhau so với tín hiệu (sau khi bù gain)
    gain_db: float | None = None  # b to/nhỏ hơn a bao nhiêu


def null_test(a: np.ndarray, b: np.ndarray, band_hz: float, block: int = 1 << 16) -> tuple[float, float]:
    """(residual dB, gain dB) trong dải 20 Hz → band_hz, tính theo khối có cửa sổ Hann chồng 50%.
    Lượt 1 tìm gain để b khớp a nhất, lượt 2 đo phần còn lại Σ|A − g·B|² so với Σ|A|²."""
    n = min(len(a), len(b), analyze.MAX_SECONDS * SR)
    win = np.hanning(block).astype(np.float32)
    freqs = np.fft.rfftfreq(block, 1 / SR)
    mask = (freqs >= 20) & (freqs < band_hz)
    starts = range(0, max(n - block, 1), block // 2)

    def spectra():
        for s in starts:
            yield np.fft.rfft(a[s:s + block] * win)[mask], np.fft.rfft(b[s:s + block] * win)[mask]

    saa = sbb = sab = 0.0
    for fa, fb in spectra():
        saa += float(np.vdot(fa, fa).real)
        sbb += float(np.vdot(fb, fb).real)
        sab += float(np.vdot(fb, fa).real)
    if saa <= 0 or sbb <= 0:
        return 0.0, 0.0
    g = sab / sbb
    resid = sum(float(np.sum(np.abs(fa - g * fb) ** 2)) for fa, fb in spectra())
    return max(-150.0, 10 * float(np.log10(max(resid, 1e-30) / saa))), -20 * float(np.log10(abs(g)))


def match(a: np.ndarray, b: np.ndarray, band_hz: float) -> Match:
    """a, b: [mẫu, kênh] @ 48 kHz."""
    am, bm = a.mean(axis=1), b.mean(axis=1)
    k, corr = find_lag(am, bm)
    m = Match(lag=k, corr=corr)
    if corr >= 0.3:
        m.band_hz = band_hz
        m.residual_db, m.gain_db = null_test(am, align(bm, k), band_hz)
    return m


def describe_residual(db: float) -> tuple[str, str]:
    """→ (mức, mô tả) cho kết quả null test."""
    if db < -70:
        return "ok", "giống hệt (chỉ khác ở mức làm tròn số)"
    if db < -40:
        return "ok", "gần như giống hệt"
    if db < -15:
        return "info", "cùng bài, cùng master nhưng khác lần encode"
    return "warn", "khác nhau nhiều (khác master / khác bản phối)"
