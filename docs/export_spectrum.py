"""Xuất phổ thật của 2 file trong demo ra docs/spectrum.json cho phần tương tác trên trang web.

Dùng đúng các hàm `ytd compare` dùng (analyze.analyze + compare.match), không làm đẹp hay sửa số.
Chạy: uv run python docs/export_spectrum.py
Cần: 2 file trong ./downloads (bản YouTube .opus và bản Upscale "[upscaled].flac" do `ytd enhance` tạo).
"""
import base64
import json
from pathlib import Path

import numpy as np

from ytd import analyze, compare

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "downloads"
STEM = "Chiếc Khăn Piêu (Live) [Wdr64FNKzUk]"
COLS, ROWS, FMAX = 160, 96, 24000  # 160 mốc thời gian × 96 dải tần, 0 → 24 kHz


def pack(spec: np.ndarray) -> str:
    """dB (≤ 0, chuẩn hoá như ytd) → 1 byte/ô = −dB làm tròn, kẹp ở sàn −110 dB. Hàng = tần số, cột = thời gian."""
    q = np.clip(np.round(-spec), 0, -analyze.SPEC_FLOOR_DB).astype(np.uint8)
    return base64.b64encode(q.tobytes()).decode()


def main() -> None:
    a = SRC / f"{STEM}.opus"
    b = compare.counterpart(a)  # bản Upscale cùng thư mục (tên mới hoặc tên cũ)
    if b is None:
        raise SystemExit(f"Không thấy bản Upscale của {a.name} — chạy: ytd enhance \"{a}\"")
    ra, rb = (analyze.analyze(p, spectro_cols=COLS, spectro_rows=ROWS, spectro_fmax=FMAX) for p in (a, b))
    for r in (ra, rb):
        if r.error:
            raise SystemExit(f"{r.path.name}: {r.error}")
    band = min(r.cutoff_hz or r.sample_rate / 2 for r in (ra, rb)) - 1500  # như compare_files
    m = compare.match(compare.load(a), compare.load(b), band)

    def side(r):
        return {
            "file": r.path.name,
            "cutoff_hz": round(r.cutoff_hz) if r.cutoff_hz else None,
            "lufs": round(r.lufs, 1) if r.lufs is not None else None,
            "spec": pack(r.spectro),
        }

    out = {
        "source": "ytd compare",
        "title": "Chiếc Khăn Piêu (Live)",
        "youtube_id": "Wdr64FNKzUk",
        "duration_s": round(ra.analyzed_seconds, 2),
        "cols": COLS, "rows": ROWS, "fmax_hz": FMAX, "floor_db": analyze.SPEC_FLOOR_DB,
        "layout": "uint8 base64, row-major [rows][cols], row 0 = 0 Hz, value = -dB",
        "null_test": {
            "band_hz": round(m.band_hz) if m.band_hz else None,
            "residual_db": round(m.residual_db, 1) if m.residual_db is not None else None,
            "lag_ms": round(m.lag / compare.SR * 1000, 2),
        },
        "youtube": side(ra),
        "ai": side(rb),
    }
    dst = ROOT / "docs" / "spectrum.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    print(f"{dst.name}: {dst.stat().st_size / 1024:.1f} KB",
          {k: v for k, v in out.items() if k not in ("youtube", "ai")},
          {k: {kk: vv for kk, vv in out[k].items() if kk != "spec"} for k in ("youtube", "ai")})


if __name__ == "__main__":
    main()
