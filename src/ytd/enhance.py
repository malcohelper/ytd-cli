"""Upscale dải cao (FlashSR) — tái tạo dải tần cao đã bị cắt.

LƯU Ý: phần trên vách cắt là âm thanh do mô hình *tái tạo*, không phải âm thanh gốc được khôi phục.
Phần dưới vách cắt được giữ nguyên 100% từ file gốc (chỉ ghép thêm dải cao tái tạo vào).

Model + PyTorch nằm trong môi trường riêng ở ~/.local/share/ytd để tool chính vẫn nhẹ.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

BASE = Path.home() / ".local" / "share" / "ytd"
SRC = BASE / "flashsr-src"
ENV = BASE / "flashsr-env"
WEIGHTS = BASE / "flashsr-weights"
PYTHON = ENV / "bin" / "python"
WORKER = Path(__file__).with_name("enhance_worker.py")

REPO = "https://github.com/jakeoneijk/FlashSR_Inference.git"
WEIGHT_URL = "https://huggingface.co/datasets/jakeoneijk/FlashSR_weights/resolve/main/"
WEIGHT_FILES = {"vae.pth": 1_655_458_345, "student_ldm.pth": 1_033_200_174, "sr_vocoder.pth": 627_900_000}
PACKAGES = ["torch", "torchaudio", "numpy", "scipy", "librosa", "soundfile", "einops", "pyyaml", "tqdm",
            "psutil", "matplotlib", "scikit-learn"]
SR = 48_000
SUFFIX = " [upscaled]"  # tên file kết quả: "<tên gốc> [upscaled].flac"
OLD_SUFFIXES = (" [AI upscaled]",)  # tên cũ — file tạo trước đây vẫn được nhận ra
TAG = "YTD_UPSCALED"  # tag đánh dấu bản Upscale — `ytd check` đọc tag này


def missing_parts() -> list[str]:
    out = []
    if not (SRC / "FlashSR" / "FlashSR.py").exists():
        out.append("mã nguồn FlashSR (~70 MB)")
    if not PYTHON.exists() or subprocess.run([str(PYTHON), "-c", "import torch, librosa, sklearn"],
                                             capture_output=True).returncode:
        out.append("PyTorch + thư viện (~1 GB)")
    for f, size in WEIGHT_FILES.items():
        p = WEIGHTS / f
        if not p.exists() or p.stat().st_size < size * 0.99:
            out.append(f"model {f} ({size / 1e9:.1f} GB)")
    return out


def install(log: Callable[[str], None]) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    if not (SRC / "FlashSR").exists():
        log("Tải mã nguồn FlashSR...")
        subprocess.run(["git", "clone", "--depth", "1", REPO, str(SRC)], check=True)
    if not PYTHON.exists():
        log("Tạo môi trường Python riêng...")
        subprocess.run(["uv", "venv", "-q", "--python", "3.12", str(ENV)], check=True)
    log("Cài PyTorch + thư viện (lần đầu mất vài phút)...")
    subprocess.run(["uv", "pip", "install", "-q", *PACKAGES], check=True,
                   env=os.environ | {"VIRTUAL_ENV": str(ENV)})
    WEIGHTS.mkdir(exist_ok=True)
    for f, size in WEIGHT_FILES.items():
        p = WEIGHTS / f
        if p.exists() and p.stat().st_size >= size * 0.99:
            continue
        log(f"Tải model {f} ({size / 1e9:.1f} GB)...")
        subprocess.run(["curl", "-fL", "-C", "-", "--progress-bar", "-o", str(p), WEIGHT_URL + f], check=True)


def decode48(path: Path) -> np.ndarray:
    """Decode toàn bộ bài → float32 [kênh, mẫu] @ 48 kHz (model chỉ làm việc ở 48 kHz)."""
    ch = int(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                             "stream=channels", "-of", "csv=p=0", str(path)],
                            capture_output=True, text=True, check=True).stdout.strip() or 2)
    ch = min(ch, 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0",
                          "-ac", str(ch), "-ar", str(SR), "-af", "aresample=filter_size=64",
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype="<f4")
    return x[: len(x) - len(x) % ch].reshape(-1, ch).T.copy()


def crossover(orig: np.ndarray, ai: np.ndarray, cutoff: float, width: float = 1000.0) -> np.ndarray:
    """Giữ nguyên file gốc dưới vách cắt, chỉ lấy phần tái tạo phía trên (chuyển tiếp mềm `width` Hz)."""
    n = orig.shape[1]
    f = np.fft.rfftfreq(n, 1 / SR)
    lo = cutoff - width
    w_ai = np.clip((f - lo) / width, 0, 1)
    w_ai = 0.5 - 0.5 * np.cos(np.pi * w_ai)  # raised-cosine
    out = np.empty_like(orig)
    for c in range(orig.shape[0]):
        spec = np.fft.rfft(orig[c]) * (1 - w_ai) + np.fft.rfft(ai[c]) * w_ai
        out[c] = np.fft.irfft(spec, n).astype(np.float32)
    return out


def output_path(src: Path) -> Path:
    return src.with_name(f"{src.stem}{SUFFIX}.flac")


def upscaled_base(stem: str) -> str | None:
    """Tên gốc nếu `stem` là bản upscale (tên mới hoặc tên cũ), ngược lại None."""
    for suf in (SUFFIX, *OLD_SUFFIXES):
        if stem.endswith(suf):
            return stem[: -len(suf)]
    return None


def is_upscaled_name(name: str) -> bool:
    return any(suf in name for suf in (SUFFIX, *OLD_SUFFIXES))


def encode(y: np.ndarray, src: Path, dst: Path, note: str) -> None:
    """Ghi FLAC 24-bit/48 kHz, chép tag + ảnh bìa từ file gốc, gắn tag đánh dấu bản Upscale."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y",
           "-f", "f32le", "-ar", str(SR), "-ac", str(y.shape[0]), "-i", "-",
           "-i", str(src), "-map", "0:a", "-map", "1:v?", "-map_metadata", "1",
           "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
           "-c:v", "copy", "-disposition:v", "attached_pic",
           "-metadata", f"{TAG}={note}", "-metadata", f"comment={note}", str(dst)]
    subprocess.run(cmd, input=np.ascontiguousarray(y.T).astype("<f4").tobytes(), check=True)


def enhance(src: Path, cutoff: float, progress: Callable[[int, int], None],
            log: Callable[[str], None]) -> Path:
    x = decode48(src)
    with tempfile.TemporaryDirectory(prefix="ytd-sr-") as tmp:
        inp, outp = Path(tmp) / "in.npy", Path(tmp) / "out.npy"
        np.save(inp, x)
        proc = subprocess.Popen(
            [str(PYTHON), str(WORKER), str(SRC), str(WEIGHTS), str(inp), str(outp), str(cutoff)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for line in proc.stdout:
            parts = line.split()
            if parts[:1] == ["PROGRESS"]:
                progress(int(parts[1]), int(parts[2]))
            elif parts[:1] == ["DEVICE"]:
                log(f"Chạy trên: {'GPU Apple (MPS)' if parts[1] == 'mps' else parts[1].upper()}")
        err = proc.stderr.read()
        if proc.wait() != 0:
            raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else "worker lỗi")
        ai = np.load(outp)
    y = crossover(x, ai, cutoff)
    peak = float(np.abs(y).max())
    if peak > 0.999:  # dải cao tái tạo có thể đẩy peak vượt 0 dBFS
        y *= 0.999 / peak
        log(f"Giảm {20 * np.log10(peak / 0.999):.2f} dB để tránh clipping")
    dst = output_path(src)
    note = (f"Upscale (FlashSR) từ {cutoff / 1000:.1f} kHz — phần trên là âm thanh tái tạo, "
            "KHÔNG phải lossless gốc")
    encode(y, src, dst, note)
    return dst
