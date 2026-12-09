"""Kiểm tra chất lượng file nhạc.

- Cắt tần số (lowpass dựng đứng) → dấu hiệu file từng bị nén lossy (MP3/AAC/Opus...).
  Ví dụ "FLAC giả" = MP3 128 kbps đổi đuôi sang FLAC sẽ bị cắt ở ~16–17 kHz.
- Transcode: MP3/AAC bitrate cao nhưng phổ cắt thấp → convert từ nguồn bitrate thấp.
- 24-bit giả: file khai báo 24-bit nhưng 8 bit thấp luôn bằng 0 (thực chất 16-bit).
- Hi-res giả: 96 kHz nhưng phổ dừng ở ~22 kHz (upsample từ CD).
- Master: loudness (LUFS), LRA, true peak, DR, clipping, stereo, DC offset.
- Phổ theo thời gian (spectrogram) để vẽ ra terminal.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

AUDIO_EXTS = {
    ".flac", ".wav", ".aif", ".aiff", ".m4a", ".alac", ".mp3", ".opus", ".ogg", ".oga",
    ".aac", ".wma", ".ape", ".wv", ".tta", ".mka", ".webm", ".mp4",
}
LOSSLESS_CODECS = {"flac", "alac", "wavpack", "ape", "tta", "mlp", "truehd", "tak"}
MAX_SECONDS = 600  # chỉ phân tích 10 phút đầu
NFFT = 8192
SPEC_FLOOR_DB = -110  # màu đen trên spectrogram
# bảng màu kiểu "intensity" (giống Spek/ffmpeg): đen → tím → đỏ → cam → vàng → trắng
CMAP = np.array([[0, 0, 0], [25, 0, 60], [90, 0, 140], [190, 0, 90], [245, 50, 10],
                 [255, 160, 0], [255, 235, 80], [255, 255, 240]], dtype=float)


def colormap(t: np.ndarray) -> np.ndarray:
    """0..1 → RGB uint8 theo CMAP."""
    pos = np.clip(t, 0, 1) * (len(CMAP) - 1)
    i = np.clip(pos.astype(int), 0, len(CMAP) - 2)
    f = (pos - i)[..., None]
    return (CMAP[i] * (1 - f) + CMAP[i + 1] * f).astype(np.uint8)


@dataclass
class Report:
    path: Path
    # --- thông tin file
    file_size: int | None = None
    container: str = "?"
    codec: str = "?"
    codec_long: str = ""
    profile: str | None = None
    lossless_container: bool = False
    sample_rate: int = 0
    channels: int = 0
    bits: int | None = None
    bitrate: int | None = None
    duration: float | None = None
    tags: dict[str, str] = field(default_factory=dict)
    encoder: str | None = None
    lame: dict | None = None
    cover: str | None = None
    # --- đo đạc
    analyzed_seconds: float = 0
    cutoff_hz: float | None = None
    cliff_db: float = 0
    fake_24bit: bool | None = None
    peak_db: float | None = None
    clip_pct: float = 0
    dr: float | None = None
    lufs: float | None = None
    lra: float | None = None
    true_peak: float | None = None
    stereo: str | None = None
    stereo_corr: float | None = None
    side_db: float | None = None
    dc_db: float | None = None
    spectro: np.ndarray | None = None  # (px_rows, cols) dB tương đối, hàng 0 = tần số thấp
    spectro_fmax: float | None = None  # tần số ở đỉnh spectrogram (mặc định = Nyquist)
    spectrum: tuple[np.ndarray, np.ndarray] | None = None  # phổ trung bình (freqs, dB)
    # --- kết luận
    verdict: str = ""
    level: str = "ok"  # ok | info | warn | bad
    notes: list[str] = field(default_factory=list)
    error: str | None = None


# ---------------------------------------------------------------- ffmpeg I/O

def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def sample_rate(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=sample_rate", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


def decode(path: Path, channels: int) -> np.ndarray:
    """Decode sang int32 nguyên bản (giữ sample rate gốc) → mảng (n, channels)."""
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-t", str(MAX_SECONDS),
         "-f", "s32le", "-acodec", "pcm_s32le", "-"],
        capture_output=True, check=True,
    )
    x = np.frombuffer(out.stdout, dtype="<i4")
    return x[: len(x) - len(x) % channels].reshape(-1, channels)


def loudness(path: Path) -> tuple[float | None, float | None, float | None]:
    """EBU R128 qua ffmpeg: (integrated LUFS, LRA, true peak dBTP)."""
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path), "-map", "0:a:0",
         "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    summary = out.stderr[out.stderr.rfind("Summary:"):]

    def grab(pattern: str) -> float | None:
        m = re.search(pattern, summary)
        if not m:
            return None
        return float("-inf") if m.group(1) == "-inf" else float(m.group(1))

    return (grab(r"I:\s+(-?[\d.]+|-inf) LUFS"), grab(r"LRA:\s+(-?[\d.]+) LU"),
            grab(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf)"))


def lame_header(path: Path) -> dict | None:
    """Đọc LAME tag trong frame đầu của MP3: phiên bản encoder, CBR/VBR, lowpass."""
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            start = 0
            if head[:3] == b"ID3":
                size = (head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | (head[9] & 0x7F)
                start = 10 + size + (10 if head[5] & 0x10 else 0)
            f.seek(start)
            data = f.read(4096)
    except OSError:
        return None
    xing = max(data.find(b"Xing"), data.find(b"Info"))
    if xing < 0:
        return None
    m = re.search(rb"(LAME|Lavc|Lavf)[\x20-\x7e]{0,5}", data[xing: xing + 400])
    if not m:
        return {"kind": "VBR" if data[xing:xing + 4] == b"Xing" else "CBR"}
    i = xing + m.start()
    version = data[i: i + 9].split(b"\x00")[0].decode("ascii", "replace").strip()
    method = data[i + 9] & 0x0F
    lowpass = data[i + 10] * 100
    kind = {1: "CBR", 2: "ABR", 3: "VBR", 4: "VBR", 5: "VBR", 6: "VBR", 8: "CBR 2-pass", 9: "ABR 2-pass"}.get(
        method, "VBR" if data[xing:xing + 4] == b"Xing" else "CBR")
    return {"version": version, "kind": kind, "lowpass": lowpass or None}


# ---------------------------------------------------------------- phân tích tín hiệu

def average_spectrum(mono: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray] | None:
    n_frames = len(mono) // NFFT
    if n_frames == 0:
        return None
    frames = mono[: n_frames * NFFT].reshape(n_frames, NFFT)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    frames = frames[rms > 10 ** (-50 / 20)]  # bỏ đoạn im lặng
    if len(frames) == 0:
        return None
    if len(frames) > 2000:
        frames = frames[np.linspace(0, len(frames) - 1, 2000).astype(int)]
    win = np.hanning(NFFT).astype(np.float32)
    power = np.mean(np.abs(np.fft.rfft(frames * win, axis=1)) ** 2, axis=0)
    freqs = np.fft.rfftfreq(NFFT, 1 / sr)
    db = 10 * np.log10(power + 1e-20)
    k = max(1, int(150 / (sr / NFFT)))  # làm mượt ~150 Hz
    db = np.convolve(db, np.ones(k) / k, mode="same")
    return freqs, db


def spectrogram(mono: np.ndarray, sr: int, cols: int, px_rows: int, fmax: float | None = None) -> np.ndarray:
    """Phổ theo thời gian: mỗi cột = 1 khoảng thời gian, mỗi hàng = 1 dải tần (tuyến tính 0 → fmax).
    fmax > Nyquist (khi so sánh 2 file khác sample rate): phần trên Nyquist để trống."""
    nfft = 4096 if sr <= 48000 else 8192
    if len(mono) < nfft:
        mono = np.pad(mono, (0, nfft - len(mono)))
    per_col = 6
    seg = len(mono) / cols
    starts = np.array([
        int(np.clip(c * seg + k * max(seg - nfft, 0) / max(per_col - 1, 1), 0, len(mono) - nfft))
        for c in range(cols) for k in range(per_col)
    ])
    frames = mono[starts[:, None] + np.arange(nfft)] * np.hanning(nfft).astype(np.float32)
    power = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).reshape(cols, per_col, -1).mean(axis=1)
    if fmax:
        n_bins = int(round(fmax / (sr / nfft))) + 1
        power = power[:, :n_bins] if n_bins <= power.shape[1] else np.pad(power, ((0, 0), (0, n_bins - power.shape[1])))
    edges = np.linspace(0, power.shape[1] - 1, px_rows + 1).astype(int)
    rows = np.stack([power[:, a:max(b, a + 1)].mean(axis=1) for a, b in zip(edges[:-1], edges[1:])])
    db = 10 * np.log10(rows + 1e-20)
    return db - np.percentile(db, 99.5)


def find_cutoff(freqs: np.ndarray, db: np.ndarray, sr: int) -> tuple[float | None, float]:
    """Tìm "vách" lowpass: mức ngay dưới f cao hơn mọi thứ phía trên f ít nhất 20 dB."""
    nyq = sr / 2
    df = freqs[1]
    w_far, w_gap = int(1000 / df), int(200 / df)
    top = int((nyq - 300) / df)
    lo, hi = int(5000 / df), int((nyq - 1500) / df)
    if hi <= lo:
        return None, 0
    suffix_max = np.maximum.accumulate(db[:top][::-1])[::-1]
    csum = np.concatenate([[0], np.cumsum(db)])
    idx = np.arange(lo, hi)
    below = (csum[idx - w_gap] - csum[idx - w_far]) / (w_far - w_gap)
    above = suffix_max[np.minimum(idx + w_gap, top - 1)]
    drop = below - above
    hits = np.flatnonzero(drop >= 20)
    if len(hits) == 0:
        return None, float(np.max(drop))
    # lấy vách đầu tiên (thấp nhất), tinh chỉnh trong 1 kHz kế tiếp;
    # không lấy vách lớn nhất vì resampler/encoder có thể để lại "bậc" thứ 2 phía trên
    first = hits[0]
    win = drop[first: first + w_far]
    best = first + int(np.argmax(win))
    return float(freqs[idx[best]]), float(drop[best])


def dynamic_range(x: np.ndarray, sr: int) -> float | None:
    """Ước lượng kiểu TT DR Meter: peak thứ 2 so với RMS của 20% block 3s to nhất."""
    block = 3 * sr
    n = len(x) // block
    if n < 2:
        return None
    vals = []
    for ch in range(x.shape[1]):
        b = x[: n * block, ch].reshape(n, block)
        rms = np.sqrt(2 * np.mean(b.astype(np.float64) ** 2, axis=1))
        peaks = np.sort(np.max(np.abs(b), axis=1))
        top = np.sort(rms)[-max(1, int(round(n * 0.2))):]
        rms_top = np.sqrt(np.mean(top ** 2))
        if rms_top <= 0:
            continue
        vals.append(20 * np.log10(peaks[-2] / rms_top))
    return float(np.mean(vals)) if vals else None


def stereo_info(raw: np.ndarray, x: np.ndarray) -> tuple[str, float | None, float | None]:
    if x.shape[1] == 1:
        return "mono", None, None
    if np.array_equal(raw[:, 0], raw[:, 1]):
        return "mono giả stereo (L = R)", 1.0, None
    left, right = x[:, 0].astype(np.float64), x[:, 1].astype(np.float64)
    denom = np.sqrt(np.sum(left ** 2) * np.sum(right ** 2))
    corr = float(np.sum(left * right) / denom) if denom else 0.0
    mid, side = np.sum((left + right) ** 2), np.sum((left - right) ** 2)
    side_db = float(10 * np.log10(side / mid)) if mid and side else None
    if corr > 0.98:
        desc = "gần như mono"
    elif corr < 0:
        desc = "lệch pha L/R (nghe mono sẽ mất tiếng)"
    elif corr < 0.3:
        desc = "stereo rất rộng"
    else:
        desc = "stereo bình thường"
    return desc, corr, side_db


def guess_source(fc: float) -> str:
    k = fc / 1000
    if k < 11:
        return "lossy bitrate rất thấp (≤ 64 kbps)"
    if k < 15:
        return "MP3/AAC ~96–112 kbps"
    if k < 16.5:
        return "AAC ~128 kbps hoặc MP3 128 kbps (encoder cũ)"
    if k < 17.3:
        return "MP3 ~128 kbps"
    if k < 18.2:
        return "MP3 ~160 kbps"
    if k < 19.3:
        return "MP3 ~192–224 kbps"
    if k < 20.8:
        return "MP3 256–320 kbps / AAC 256 / Opus (YouTube, Spotify...)"
    return "lossy bitrate rất cao, hoặc master bị lọc sẵn"


# ---------------------------------------------------------------- tổng hợp

def read_metadata(r: Report, info: dict) -> dict:
    streams = info.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise ValueError("không có luồng audio")
    fmt = info.get("format", {})
    r.container = fmt.get("format_long_name") or fmt.get("format_name") or "?"
    r.file_size = int(fmt["size"]) if fmt.get("size") else r.path.stat().st_size
    r.codec = audio.get("codec_name", "?")
    r.codec_long = audio.get("codec_long_name", "")
    r.profile = audio.get("profile")
    r.lossless_container = r.codec in LOSSLESS_CODECS or r.codec.startswith("pcm_")
    r.sample_rate = int(audio.get("sample_rate") or 0)
    r.channels = int(audio.get("channels") or 1)
    bits = audio.get("bits_per_raw_sample") or audio.get("bits_per_sample")
    r.bits = int(bits) if bits and int(bits) > 0 and r.lossless_container else None
    br = audio.get("bit_rate") or fmt.get("bit_rate")
    r.bitrate = int(br) if br else None
    r.duration = float(fmt["duration"]) if fmt.get("duration") else None

    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    tags.update({k.lower(): v for k, v in (audio.get("tags") or {}).items()})
    r.tags = tags
    r.encoder = tags.get("encoder") or tags.get("encoded_by") or tags.get("vendor")
    pic = next((s for s in streams if (s.get("disposition") or {}).get("attached_pic")), None)
    if pic:
        r.cover = f"{pic.get('width')}×{pic.get('height')} {pic.get('codec_name', '').upper()}"
    elif "metadata_block_picture" in tags:
        r.cover = "có (nhúng trong tag)"
    if r.codec == "mp3":
        r.lame = lame_header(r.path)
    return audio


def analyze(path: Path, spectro_cols: int | None = None, spectro_rows: int = 44,
            spectro_fmax: float | None = None) -> Report:
    r = Report(path=path)
    try:
        read_metadata(r, probe(path))
        raw = decode(path, r.channels)
        if len(raw) == 0:
            raise ValueError("không decode được audio")
        r.analyzed_seconds = len(raw) / r.sample_rate
        if r.bits == 24:
            r.fake_24bit = not np.any(raw & 0x0000FF00)
        x = raw.astype(np.float32) / 2**31
        r.stereo, r.stereo_corr, r.side_db = stereo_info(raw, x)
        del raw

        peak = float(np.max(np.abs(x)))
        r.peak_db = 20 * np.log10(peak) if peak > 0 else -200
        r.clip_pct = float(np.mean(np.abs(x) >= 0.999) * 100)
        r.dr = dynamic_range(x, r.sample_rate)
        dc = float(np.max(np.abs(x.mean(axis=0))))
        r.dc_db = 20 * np.log10(dc) if dc > 0 else None

        mono = x.mean(axis=1)
        del x
        spec = average_spectrum(mono, r.sample_rate)
        if spec is None:
            raise ValueError("file im lặng hoặc quá ngắn")
        r.spectrum = spec
        r.cutoff_hz, r.cliff_db = find_cutoff(*spec, r.sample_rate)
        if spectro_cols:
            r.spectro_fmax = spectro_fmax or r.sample_rate / 2
            r.spectro = spectrogram(mono, r.sample_rate, spectro_cols, spectro_rows, r.spectro_fmax)
        r.lufs, r.lra, r.true_peak = loudness(path)
    except (subprocess.CalledProcessError, ValueError, KeyError, OSError) as e:
        r.error = "ffmpeg không đọc được file" if isinstance(e, subprocess.CalledProcessError) else str(e)
        r.level, r.verdict = "bad", f"Không phân tích được: {r.error}"
        return r

    judge(r)
    return r


def judge(r: Report) -> None:
    fc = r.cutoff_hz
    if fc is not None and r.sample_rate > 48000 and fc > 28000:
        # hi-res thật: có nội dung trên 28 kHz, vách ở đây chỉ là bộ lọc chống alias của ADC
        r.notes.append(f"Có nội dung đến {fc / 1000:.1f} kHz — hi-res thật")
        fc = r.cutoff_hz = None

    if fc is None:
        if r.lossless_container:
            r.level, r.verdict = "ok", "Không thấy cắt tần số — có vẻ là lossless thật"
        else:
            r.level, r.verdict = "info", "File lossy nhưng không thấy cắt tần rõ (bitrate cao)"
    elif r.lossless_container and r.sample_rate > 44100 and fc >= 21000:
        r.level = "warn"
        r.verdict = (f"{r.sample_rate / 1000:g} kHz nhưng phổ dừng ở {fc / 1000:.1f} kHz → resample/upsample "
                     "từ 44.1/48 kHz (vẫn có thể là lossless chất lượng CD)")
    elif r.lossless_container:
        r.level = "bad"
        r.verdict = f"Lossless giả: phổ bị cắt ở {fc / 1000:.1f} kHz → nhiều khả năng convert từ {guess_source(fc)}"
    elif r.codec in ("mp3", "aac") and (r.bitrate or 0) >= 250_000 and fc < 18000:
        r.level = "bad"
        r.verdict = (f"Transcode: {r.codec.upper()} {r.bitrate // 1000} kbps nhưng phổ cắt ở {fc / 1000:.1f} kHz "
                     f"→ convert lên từ nguồn {guess_source(fc)}")
    else:
        r.level = "info"
        r.verdict = f"File lossy, cắt ở {fc / 1000:.1f} kHz — tương đương {guess_source(fc)}"

    upscaled = r.tags.get("ytd_upscaled")
    if upscaled:  # file do `ytd enhance` tạo ra: phổ đầy nhưng dải cao là âm tái tạo
        r.level = "warn"
        m = re.search(r"từ ([\d.]+) kHz", upscaled)
        r.verdict = (f"Bản Upscale (FlashSR) từ {m.group(1)} kHz — dải trên là âm tái tạo, KHÔNG phải lossless gốc"
                     if m else f"Bản Upscale — {upscaled}")

    if r.fake_24bit:
        if r.level == "ok":
            r.level, r.verdict = "warn", "Lossless thật, nhưng 24-bit giả: 8 bit thấp luôn = 0 → thực chất 16-bit"
        else:
            r.notes.append("24-bit giả: 8 bit thấp luôn = 0 → thực chất là 16-bit")

    if r.lufs is not None and r.lufs != float("-inf"):
        if r.lufs > -9:
            r.notes.append(f"Master rất to ({r.lufs:.1f} LUFS) — đặc trưng loudness war")
        elif r.lufs < -20:
            r.notes.append(f"Master khá nhỏ ({r.lufs:.1f} LUFS) — thường gặp ở nhạc cổ điển / bản master cũ")
    if r.dr is not None:
        if r.dr <= 7:
            r.notes.append(f"Dải động hẹp (DR{r.dr:.0f}) → master bị nén/limit mạnh")
        elif r.dr <= 10:
            r.notes.append(f"Dải động trung bình (DR{r.dr:.0f})")
        else:
            r.notes.append(f"Dải động tốt (DR{r.dr:.0f})")
    if r.true_peak is not None and r.true_peak > 0:
        r.notes.append(f"True peak {r.true_peak:+.1f} dBTP > 0 → méo inter-sample khi phát/convert")
    if r.clip_pct >= 0.01:
        r.notes.append(f"Có clipping: {r.clip_pct:.2f}% sample chạm 0 dBFS")
    if r.stereo and ("giả" in r.stereo or "lệch pha" in r.stereo):
        r.notes.append(f"Stereo: {r.stereo}")
    if r.dc_db is not None and r.dc_db > -40:
        r.notes.append(f"DC offset cao ({r.dc_db:.0f} dBFS) — lỗi khâu thu/master")
    if r.lame and r.lame.get("lowpass") and fc and abs(r.lame["lowpass"] - fc) > 1500:
        r.notes.append(f"Header LAME ghi lowpass {r.lame['lowpass'] / 1000:.1f} kHz nhưng phổ thật cắt ở "
                       f"{fc / 1000:.1f} kHz → nguồn trước khi encode đã bị cắt")
    if r.duration and r.duration > r.analyzed_seconds + 1:
        r.notes.append(f"Phổ/DR chỉ phân tích {r.analyzed_seconds / 60:.0f} phút đầu")
    if fc is not None and r.level == "bad":
        r.notes.append("Lưu ý: bản thu âm cũ / master bị lọc sẵn cũng có thể bị cắt — xem thêm phổ bên trên")


def collect_files(target: Path) -> list[Path]:
    if target.is_dir():
        return sorted(p for p in target.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file())
    return [target]
