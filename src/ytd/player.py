"""Trình phát trên terminal: phổ tần số live (cột + thác phổ) và nghe A/B giữa nhiều bản.

Mọi bản đều được decode về 48 kHz và căn thời gian theo bản đầu tiên, nên khi đổi bản
(Tab / 1-9) nhạc chạy tiếp đúng chỗ đang nghe. Trục ngang của cả cột phổ lẫn thác phổ là
tần số → nhìn thẳng xuống là thấy dải cao đang lên tới đâu.
"""

from __future__ import annotations

import os
import re
import select
import shutil
import sys
import termios
import time
import tty
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ytd import analyze, compare, enhance

SR = enhance.SR
NFFT = 4096
WIN = np.hanning(NFFT).astype(np.float32)
NORM = (WIN.sum() / 2) ** 2  # sin biên độ 1 (full scale) → 0 dB
DB_TOP, DB_BOT = -20.0, -130.0  # thang dBFS của cột phổ / thác phổ
REACH_DB = -120.0  # trên mức này coi là "có tín hiệu" khi tính tần cao nhất
FPS = 30
WF_STEP = 0.1  # giây nhạc cho mỗi nửa dòng thác phổ (1 dòng = 0.2 s)
FALL_DB = 45.0  # cột phổ rơi bao nhiêu dB mỗi giây
PEAK_FALL_DB = 12.0
TRACK_RGB = [(0, 175, 255), (255, 60, 200), (120, 220, 90), (255, 190, 0)]
BLOCKS = " ▁▂▃▄▅▆▇█"
CUT_RGB, REACH_RGB, AI_RGB, BAND_RGB = (255, 70, 70), (80, 230, 255), (230, 90, 230), (255, 210, 60)
OUT_RGB = (70, 70, 70)  # cột phổ nằm ngoài dải đang lọc
KEYS = ("Space dừng/phát · ←/→ tua 5s · ↑/↓ âm lượng · Tab/1-9 đổi bản · f lọc tần số · s dịch xuống"
        " · l thang log · q thoát")
BAND_EDGE = 200.0  # độ rộng vùng chuyển tiếp của bộ lọc (Hz) — mượt để không bị "ringing"
BAND_PAD = 2048  # mẫu đệm mỗi bên khi lọc từng đoạn (dài hơn hẳn đáp ứng xung của bộ lọc)
SHIFT_TO = 1000.0  # chế độ dịch xuống: mép dưới của dải được đưa về 1 kHz
MAX_BOOST_DB = 60.0


def fg(rgb) -> str:
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def bg(rgb) -> str:
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


DIM, BOLD, RESET = "\x1b[2m", "\x1b[1m", "\x1b[0m"


@dataclass
class Track:
    path: Path
    audio: np.ndarray  # [mẫu, 2] float32 @ 48 kHz, đã căn theo bản đầu
    desc: str  # "AAC · 44.1 kHz · 127 kbps"
    cutoff: float | None  # vách cắt đo từ chính bản này
    ai_from: float | None = None  # bản Upscale: dải trên tần số này là âm tái tạo
    rgb: tuple = (255, 255, 255)
    spec: tuple | None = None  # phổ trung bình (freqs, dB) — để tính độ khuếch đại khi lọc


def load_track(path: Path, ref: np.ndarray | None) -> tuple[Track, int]:
    """Decode + đo vách cắt + căn thời gian theo ref. Trả về (track, độ lệch mẫu)."""
    audio = compare.load(path)
    lag = 0
    if ref is not None:
        lag, corr = compare.find_lag(ref.mean(axis=1), audio.mean(axis=1))
        lag = lag if corr >= 0.3 else 0  # không giống nhau → không căn
        audio = compare.align(audio, lag)
    spec = analyze.average_spectrum(audio[: analyze.MAX_SECONDS * SR].mean(axis=1), SR)
    cutoff = analyze.find_cutoff(*spec, SR)[0] if spec else None
    info = analyze.probe(path)
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    tags = {k.lower(): v for src in (info.get("format", {}), stream)
            for k, v in (src.get("tags") or {}).items()}
    br = stream.get("bit_rate") or info.get("format", {}).get("bit_rate")
    desc = " · ".join(filter(None, [stream.get("codec_name", "?").upper(),
                                    f"{int(stream.get('sample_rate') or 0) / 1000:g} kHz",
                                    f"{int(br) // 1000} kbps" if br else None]))
    ai_from = None
    if note := tags.get(enhance.TAG.lower()):
        mt = re.search(r"từ ([\d.]+) kHz", note)
        ai_from = float(mt.group(1)) * 1000 if mt else None
        desc += " · Upscale"
    return Track(path, audio, desc, None if ai_from else cutoff, ai_from, spec=spec), lag


# ---------------------------------------------------------------- bộ lọc tần số

@dataclass(frozen=True)
class Band:
    lo: float  # Hz (0 = không chặn dưới)
    hi: float  # Hz (SR/2 = không chặn trên)
    gain_db: float = 0.0  # tự tăng âm lượng cho dải nhỏ (vd phần trên 20 kHz)
    shift: float = 0.0  # Hz dịch xuống (0 = nghe nguyên tần số)

    def describe(self) -> str:
        if self.lo <= 0:
            rng = f"dưới {self.hi / 1000:g} kHz"
        elif self.hi >= SR / 2:
            rng = f"trên {self.lo / 1000:g} kHz"
        else:
            rng = f"{self.lo / 1000:g}–{self.hi / 1000:g} kHz"
        s = f"Lọc {rng}"
        if self.gain_db >= 1:
            s += f" · tăng +{self.gain_db:.0f} dB"
        if self.shift:
            s += (f" · dịch xuống {self.shift / 1000:g} kHz → nghe ở "
                  f"{(self.lo - self.shift) / 1000:g}–{(self.hi - self.shift) / 1000:g} kHz")
        return s


def parse_band(text: str) -> tuple[float, float] | None:
    """'20' / '20-' → trên 20 kHz · '-5' → dưới 5 kHz · '1-4' → 1–4 kHz · '' / 'off' → tắt.

    Raise ValueError nếu không hợp lệ. Đơn vị kHz (chữ 'k' tuỳ ý).
    """
    t = text.strip().lower().replace("khz", "").replace("k", "").replace(" ", "").replace("–", "-")
    if t in ("", "0", "off", "tat", "tắt"):
        return None
    lo_s, sep, hi_s = t.partition("-")
    try:
        lo = float(lo_s) * 1000 if lo_s else 0.0
        hi = float(hi_s) * 1000 if (sep and hi_s) else SR / 2
    except ValueError:
        raise ValueError("viết theo kHz, vd 20 · -5 · 1-4") from None
    lo, hi = max(0.0, lo), min(SR / 2, hi)
    if hi - lo < 100:
        raise ValueError("dải lọc phải rộng ít nhất 0.1 kHz, trong khoảng 0–24 kHz")
    return lo, hi


def make_band(tracks: list[Track], lo: float, hi: float, shift: bool) -> Band:
    """Tăng âm lượng sao cho dải lọc nghe to gần bằng cả bài (−6 dB), tối đa +60 dB.

    Tính theo bản có nhiều năng lượng trong dải nhất và dùng chung cho mọi bản → khi A/B,
    bản không có gì trong dải sẽ im thật sự chứ không bị khuếch đại nhiễu lên bằng bản kia.
    """
    ratios = []
    for t in tracks:
        if t.spec:
            f, db = t.spec
            p = 10 ** (db / 10)
            ratios.append(p[(f >= lo) & (f <= hi)].sum() / max(p.sum(), 1e-30))
    r = max(ratios, default=1.0)
    gain = float(np.clip(-10 * np.log10(max(r, 1e-30)) - 6, 0, MAX_BOOST_DB))
    sh = max(0.0, lo - SHIFT_TO) if shift and lo >= 2 * SHIFT_TO else 0.0
    return Band(lo, hi, round(gain), sh)


def band_mask(freqs: np.ndarray, lo: float, hi: float) -> np.ndarray:
    m = np.ones_like(freqs)
    if lo > 0:
        m *= np.clip((freqs - (lo - BAND_EDGE / 2)) / BAND_EDGE, 0, 1)
    if hi < SR / 2:
        m *= np.clip(((hi + BAND_EDGE / 2) - freqs) / BAND_EDGE, 0, 1)
    return 0.5 - 0.5 * np.cos(np.pi * m)  # sườn cosine — đáp ứng xung tắt nhanh


def band_chunk(audio: np.ndarray, start: int, n: int, band: Band) -> np.ndarray:
    """Lọc đoạn [start, start+n) bằng FFT, có đệm 2 bên → ghép các đoạn liên tiếp vẫn liền mạch.

    Không giữ trạng thái giữa các lần gọi (cả bài đã nằm trong RAM), nên tua / đổi bản tức thì.
    Chế độ dịch xuống: lấy tín hiệu giải tích (chỉ tần dương) rồi nhân e^{-j2πf·t} theo thời gian
    tuyệt đối → dịch nguyên dải xuống mà không bị gập phổ, pha liên tục giữa các đoạn.
    """
    L = 1 << int(np.ceil(np.log2(n + 2 * BAND_PAD)))
    s0 = start - BAND_PAD
    a, b = max(0, s0), min(len(audio), s0 + L)
    seg = np.zeros((L, audio.shape[1]), np.float32)
    if b > a:
        seg[a - s0: b - s0] = audio[a:b]
    # dịch xuống cần tín hiệu giải tích: nếu dải chạm Nyquist thì mép đó bị dựng đứng → đáp ứng xung
    # dài hơn phần đệm, nối đoạn bị lệch. Bo mép trên xuống dưới Nyquist một chút cho mượt.
    hi = min(band.hi, SR / 2 - BAND_EDGE) if band.shift else band.hi
    X = np.fft.rfft(seg, axis=0) * band_mask(np.fft.rfftfreq(L, 1 / SR), band.lo, hi)[:, None]
    if band.shift:
        Z = np.zeros((L, seg.shape[1]), np.complex128)
        Z[: L // 2 + 1] = X
        Z[1: L // 2] *= 2
        idx = np.arange(BAND_PAD, BAND_PAD + n)
        analytic = np.fft.ifft(Z, axis=0)[idx]
        phase = np.mod((s0 + idx).astype(np.float64) * (band.shift / SR), 1.0)
        y = np.real(analytic * np.exp(-2j * np.pi * phase)[:, None])
    else:
        y = np.fft.irfft(X, n=L, axis=0)[BAND_PAD: BAND_PAD + n]
    return (y * 10 ** (band.gain_db / 20)).astype(np.float32)


@dataclass
class Engine:
    """Phát audio qua sounddevice; không có thiết bị âm thanh thì chạy theo đồng hồ (chỉ hiển thị).

    Luồng audio là chủ của `pos` và `cur`; luồng giao diện chỉ gửi yêu cầu (`seek_req`, `want`)
    để hai luồng không giẫm lên nhau.
    """
    tracks: list[Track]
    pos: int = 0
    cur: int = 0  # bản đang phát ra loa
    want: int = 0  # bản người dùng chọn (callback chuyển sang, có crossfade)
    seek_req: int | None = None
    band: Band | None = None  # bộ lọc người dùng chọn (thay cả object → đổi nguyên tử)
    paused: bool = False
    vol: float = 1.0
    stream: object = None
    latency: float = 0.0
    error: str | None = None
    _clock: float = field(default_factory=time.monotonic)

    @property
    def length(self) -> int:
        return max(len(t.audio) for t in self.tracks)

    @property
    def ended(self) -> bool:
        return self.pos >= self.length and self.seek_req is None

    def start(self) -> None:
        if mode := os.environ.get("YTD_NO_AUDIO"):  # "quiet" = không hiện cảnh báo (dùng khi quay demo)
            self.error = None if mode == "quiet" else "tắt âm thanh (YTD_NO_AUDIO)"
            return
        try:
            import sounddevice as sd
            self.stream = sd.OutputStream(samplerate=SR, channels=2, dtype="float32", callback=self._callback)
            self.stream.start()
            self.latency = float(self.stream.latency)
        except Exception as e:  # noqa: BLE001 — không có loa / PortAudio lỗi: vẫn xem phổ được
            self.stream, self.error = None, str(e) or type(e).__name__

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()

    def _chunk(self, cfg: tuple[int, Band | None], start: int, n: int) -> np.ndarray:
        track, band = cfg
        audio = self.tracks[track].audio
        if band is not None:
            return band_chunk(audio, start, n, band)
        a = audio[start:start + n]
        return a if len(a) == n else np.pad(a, ((0, n - len(a)), (0, 0)))

    def _apply_requests(self) -> tuple[int, Band | None] | None:
        """Áp yêu cầu tua / đổi bản / đổi bộ lọc. Trả về cấu hình cũ nếu vừa đổi (để crossfade)."""
        if (req := self.seek_req) is not None:
            self.pos, self.seek_req = req, None
        cfg = (self.want, self.band)
        old, self._cfg = getattr(self, "_cfg", cfg), cfg
        self.cur = cfg[0]
        return old if old != cfg else None

    def _callback(self, out, frames, _time, _status) -> None:
        old = self._apply_requests()
        if self.paused or self.pos >= self.length:
            out.fill(0)
            self.paused = True
            return
        try:
            y = self._chunk(self._cfg, self.pos, frames)
            if old is not None:  # crossfade 10 ms để đổi bản / đổi bộ lọc không bị "bụp"
                n = min(frames, SR // 100)
                ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
                y = y.copy()
                y[:n] = y[:n] * ramp + self._chunk(old, self.pos, n) * (1 - ramp)
            out[:] = np.clip(y * self.vol, -1, 1)
        except Exception as e:  # noqa: BLE001 — lỗi trong luồng audio thì im lặng, báo lên giao diện
            out.fill(0)
            self.error = f"lỗi xử lý âm thanh: {e}"
        self.pos += frames

    def tick(self) -> None:
        """Chế độ không có âm thanh: tự áp yêu cầu và tăng vị trí theo thời gian thực."""
        now = time.monotonic()
        if self.stream is None:
            self._apply_requests()
            if not self.paused:
                self.pos = min(self.length, self.pos + int((now - self._clock) * SR))
                self.paused = self.pos >= self.length
        self._clock = now

    def visible_pos(self) -> int:
        """Vị trí đang thực sự phát ra loa (trừ độ trễ buffer)."""
        if self.seek_req is not None:
            return self.seek_req
        return max(0, self.pos - (0 if self.paused else int(self.latency * SR)))

    def seek(self, sec: float) -> None:
        base = self.seek_req if self.seek_req is not None else self.pos
        target = int(np.clip(base + sec * SR, 0, self.length))
        if self.pos >= self.length and target < self.length:
            self.paused = False  # đang ở cuối bài mà tua lại → phát tiếp
        self.seek_req = target

    def toggle_pause(self) -> None:
        if self.ended:
            self.seek_req = 0
            self.paused = False
        else:
            self.paused = not self.paused


def fmt_time(samples: int) -> str:
    s = int(samples / SR)
    return f"{s // 60}:{s % 60:02d}"


def clip_text(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


class Screen:
    LEFT = 7  # lề trái: nhãn dB / nhãn bản

    def __init__(self, engine: Engine):
        self.e = engine
        self.log = False
        self.size = (0, 0)
        self.prev: list[str | None] = []  # dòng đã vẽ → chỉ ghi lại dòng thay đổi
        self.disp = self.peak = None
        self.typing: str | None = None  # đang gõ dải lọc (sau khi bấm f)
        self.flash: tuple[str, float] = ("", 0.0)  # thông báo tạm (nội dung, hết hạn lúc)
        from ytd import hearing
        saved = hearing.saved_result()  # kết quả `ytd test` của tai nghe/loa đang dùng
        self.hear_hi: float | None = saved[1].get("hi") if saved else None

    # ------------------------------------------------ bố cục
    def layout(self) -> None:
        w, h = shutil.get_terminal_size((100, 30))
        if (w, h) == self.size:
            return
        self.size = (w, h)
        self.cols = max(10, w - self.LEFT - 1)
        rest = max(4, h - 3 - 1 - 2)  # header 3 · trục tần 1 · footer 2
        self.bar_h = max(3, rest // 2)
        self.wf_h = max(1, rest - self.bar_h)
        self.wf_row0 = 3 + self.bar_h + 1  # dòng (0-based) đầu tiên của thác phổ
        self.set_scale()
        sys.stdout.write("\x1b[0m\x1b[2J")
        self.prev = [None] * h

    def set_scale(self) -> None:
        edges = np.geomspace(30, SR / 2, self.cols + 1) if self.log else np.linspace(0, SR / 2, self.cols + 1)
        self.edges = edges
        self.starts = np.minimum((edges[:-1] / (SR / NFFT)).astype(int), NFFT // 2)
        self.disp = np.full(self.cols, DB_BOT)
        self.peak = np.full(self.cols, DB_BOT)
        self.reset_waterfall(self.e.visible_pos())

    def reset_waterfall(self, at: int) -> None:
        self.wf: deque[tuple[np.ndarray, int]] = deque(maxlen=self.wf_h * 2 + 2)  # mới nhất ở đầu
        self.wf_n = 0  # tổng số nửa dòng đã thêm (chỉ số tuyệt đối)
        self.wf_pos = at
        self.wf_lines: dict[int, str] = {}  # dòng tuyệt đối → chuỗi đã render
        self.wf_drawn = None  # số dòng hoàn chỉnh lúc vẽ lần trước (để cuộn)

    def col_of(self, hz: float) -> int:
        return int(np.clip(np.searchsorted(self.edges, hz) - 1, 0, self.cols - 1))

    # ------------------------------------------------ tín hiệu
    def spectrum(self, at: int, track: int) -> np.ndarray:
        a = self.e.tracks[track].audio
        seg = a[max(0, at - NFFT):at].mean(axis=1)
        if len(seg) < NFFT:
            seg = np.pad(seg, (NFFT - len(seg), 0))
        p = np.abs(np.fft.rfft(seg * WIN)) ** 2 / NORM
        return 10 * np.log10(np.maximum.reduceat(p, self.starts) + 1e-30)

    def update(self, dt: float) -> None:
        at, tr = self.e.visible_pos(), self.e.want
        cur = self.spectrum(at, tr)
        self.disp = np.maximum(cur, self.disp - FALL_DB * dt)
        self.peak = np.maximum(cur, self.peak - PEAK_FALL_DB * dt)
        if at < self.wf_pos or at - self.wf_pos > 5 * SR:  # vừa tua → làm lại thác phổ
            self.reset_waterfall(at)
        while at - self.wf_pos >= WF_STEP * SR:
            self.wf_pos += int(WF_STEP * SR)
            self.wf.appendleft((self.spectrum(self.wf_pos, tr), tr))
            self.wf_n += 1

    def reach(self) -> float | None:
        """Tần số cao nhất đang có tín hiệu (theo cột phổ đã làm mượt)."""
        hit = np.flatnonzero(self.disp > REACH_DB)
        return float(self.edges[hit[-1] + 1]) if len(hit) else None

    # ------------------------------------------------ vẽ
    def header(self) -> list[str]:
        e, w = self.e, self.size[0]
        t = e.tracks[e.want]
        state = "⏸ TẠM DỪNG" if e.paused else "▶ ĐANG PHÁT"
        line1 = f"{BOLD}{state}{RESET}  {fg(t.rgb)}{BOLD}{clip_text(t.path.name, w - 14)}{RESET}"
        if len(e.tracks) > 1:
            line1 += "   " + " ".join(
                (f"{fg(tr.rgb)}{BOLD}[{i + 1}]{RESET}" if i == e.want else f"{DIM}[{i + 1}]{RESET}")
                for i, tr in enumerate(e.tracks))
        if t.ai_from:
            cut = f"{RESET}{fg(AI_RGB)}phổ trên {t.ai_from / 1000:.1f} kHz là âm tái tạo{RESET}{DIM}"
        elif t.cutoff:
            cut = f"vách cắt {t.cutoff / 1000:.1f} kHz"
        else:
            cut = "không có vách cắt"
        line2 = f"{DIM}{t.desc} · {cut} · âm lượng {e.vol * 100:.0f}%{RESET}"
        pos, n = e.visible_pos(), e.length
        bar_w = max(10, w - 16)
        done = int(bar_w * min(pos, n) / max(n, 1))
        line3 = (f"{fmt_time(pos):>6} {fg(t.rgb)}{'━' * done}{RESET}{DIM}{'─' * (bar_w - done)}{RESET} "
                 f"{fmt_time(n)}")
        return [line1, line2, line3]

    def bars(self) -> list[str]:
        t = self.e.tracks[self.e.want]
        span = DB_TOP - DB_BOT
        hh = np.clip((self.disp - DB_BOT) / span, 0, 1) * self.bar_h * 8
        ph = np.clip((self.peak - DB_BOT) / span, 0, 1) * self.bar_h * 8
        ai_col = self.col_of(t.ai_from) if t.ai_from else self.cols
        mid = (self.edges[:-1] + self.edges[1:]) / 2
        band = self.e.band
        inb = (mid >= band.lo) & (mid <= band.hi) if band else np.ones(self.cols, bool)
        lines = []
        for li in range(self.bar_h):
            rb = self.bar_h - 1 - li  # hàng tính từ dưới lên
            row_rgb = tuple(int(v) for v in analyze.colormap(np.array([0.3 + 0.7 * (rb + 0.5) / self.bar_h]))[0])
            ai_rgb = (min(255, row_rgb[0] // 2 + 128), row_rgb[1] // 3, min(255, row_rgb[2] // 2 + 128))
            label = {0: f"{DB_TOP:.0f}", self.bar_h - 1: f"{DB_BOT:.0f}"}.get(li, "")
            parts = [f"{DIM}{label:>{self.LEFT - 1}} {RESET}"]
            fill = np.clip(hh - rb * 8, 0, 8).astype(int)
            # vạch đỉnh: chỉ vẽ ở ô trống, bỏ hàng dưới cùng (nhiễu nền rất nhỏ cứ nhấp nháy)
            peak_here = (ph >= rb * 8) & (ph < (rb + 1) * 8) & (fill == 0) & (rb > 0)
            color = None
            for c in range(self.cols):
                if peak_here[c]:
                    ch, want = "▔", (230, 230, 230)
                else:
                    ch = BLOCKS[fill[c]]
                    want = OUT_RGB if not inb[c] else ai_rgb if c >= ai_col else row_rgb
                if ch != " " and want != color:
                    parts.append(fg(want))
                    color = want
                parts.append(ch)
            parts.append(RESET)
            lines.append("".join(parts))
        return lines

    def axis(self) -> str:
        t = self.e.tracks[self.e.want]
        marks = {}
        if t.cutoff:
            marks[self.col_of(t.cutoff)] = f"{BOLD}{fg(CUT_RGB)}▲"
        if t.ai_from:
            marks[self.col_of(t.ai_from)] = f"{BOLD}{fg(AI_RGB)}▲"
        if (r := self.reach()) is not None:
            marks[self.col_of(r - 1)] = f"{BOLD}{fg(REACH_RGB)}◆"
        if band := self.e.band:
            if band.lo > 0:
                marks[self.col_of(band.lo)] = f"{BOLD}{fg(BAND_RGB)}["
            if band.hi < SR / 2:
                marks[self.col_of(band.hi - 1)] = f"{BOLD}{fg(BAND_RGB)}]"
        chars = [" "] * self.cols
        if self.log:
            ticks = [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
        else:
            step = next(s for s in (2000, 4000, 6000, 8000, 12000) if SR / 2 / s <= self.cols / 6)
            ticks = list(range(0, SR // 2 + 1, step))
        for f in ticks:
            label = f"{f / 1000:g}k" if f >= 1000 or f == 0 else str(f)
            pos = min(self.col_of(f) if f else 0, self.cols - len(label))
            span = range(max(0, pos - 1), min(self.cols, pos + len(label) + 1))
            if all(chars[i] == " " and i not in marks for i in span):
                chars[pos: pos + len(label)] = label
        out = [f"{DIM}{'Hz':>{self.LEFT - 1}} "]
        for i, ch in enumerate(chars):
            out.append(f"{RESET}{marks[i]}{RESET}{DIM}" if i in marks else ch)
        return "".join(out) + RESET

    def wf_line(self, k: int) -> str:
        """Dòng thác phổ tuyệt đối k: nửa trên = nửa dòng 2k+1 (mới hơn), nửa dưới = 2k."""
        if k in self.wf_lines:
            return self.wf_lines[k]
        halves = []
        for i in (2 * k + 1, 2 * k):
            j = self.wf_n - 1 - i
            halves.append(self.wf[j] if 0 <= i and j < len(self.wf) else (np.full(self.cols, -999.0), -1))
        (top, tr), (bot, _) = halves
        rgb_t = analyze.colormap((top - DB_BOT) / (DB_TOP - DB_BOT))
        rgb_b = analyze.colormap((bot - DB_BOT) / (DB_TOP - DB_BOT))
        label = f"{fg(self.e.tracks[tr].rgb)}{tr + 1:>{self.LEFT - 1}}" if tr >= 0 else " " * (self.LEFT - 1)
        parts = [f"{label} {RESET}"]
        prev = None
        for c in range(self.cols):
            key = (tuple(rgb_t[c]), tuple(rgb_b[c]))
            if key != prev:
                parts.append(fg(key[0]) + bg(key[1]))
                prev = key
            parts.append("▀")
        parts.append(RESET)
        s = self.wf_lines[k] = "".join(parts)
        return s

    def waterfall(self) -> tuple[list[str], int]:
        """Các dòng thác phổ (mới nhất trên cùng) + số dòng cần cuộn so với lần vẽ trước."""
        done = self.wf_n // 2  # chỉ hiện dòng đã đủ 2 nửa
        for k in [k for k in self.wf_lines if k < done - self.wf_h - 1]:
            del self.wf_lines[k]
        lines = [self.wf_line(done - 1 - j) if done - 1 - j >= 0 else "" for j in range(self.wf_h)]
        scroll = 0 if self.wf_drawn is None else done - self.wf_drawn
        self.wf_drawn = done
        return lines, scroll if 0 < scroll < self.wf_h else 0

    def footer(self) -> list[str]:
        e, w = self.e, self.size[0]
        t = e.tracks[e.want]
        r = self.reach()
        segs = []
        if band := e.band:
            segs.append((f"[ ] {band.describe()}", BOLD + fg(BAND_RGB)))
            if not band.shift and band.lo >= SHIFT_TO * 2:
                if self.hear_hi and band.lo >= self.hear_hi - BAND_EDGE:
                    segs.append((f"bạn chỉ nghe tới {self.hear_hi / 1000:.1f} kHz (ytd test) → bấm s để dịch xuống",
                                 "\x1b[33m"))
                elif not self.hear_hi and band.lo >= 16000:
                    segs.append(("tai thường chỉ nghe tới ~16–18 kHz → s: dịch xuống · đo tai: ytd test",
                                 "\x1b[33m"))
        if time.monotonic() < self.flash[1]:
            segs.append((self.flash[0], "\x1b[33m"))
        segs.append((f"◆ đang lên tới {r / 1000:.1f} kHz", fg(REACH_RGB)) if r else ("◆ im lặng", DIM))
        if t.cutoff:
            segs.append((f"▲ vách cắt {t.cutoff / 1000:.1f} kHz", fg(CUT_RGB)))
        if t.ai_from:
            segs.append((f"▲▇ phần tái tạo (trên {t.ai_from / 1000:.1f} kHz)", fg(AI_RGB)))
        if e.ended:
            segs.append(("Hết bài — Space phát lại, ← tua lại", BOLD))
        if e.error:
            segs.append((f"⚠ không có âm thanh: {e.error}", "\x1b[33m"))
        out, used = [], 0
        for text, style in segs:
            if used + len(text) + 3 > w:
                break
            out.append(f"{style}{text}{RESET}")
            used += len(text) + 3
        if self.typing is not None:
            prompt = (f"{BOLD}{fg(BAND_RGB)}Lọc tần số (kHz):{RESET} {self.typing}\x1b[7m \x1b[27m  "
                      f"{DIM}vd 20 = trên 20k · -5 = dưới 5k · 1-4 · để trống = tắt · Enter áp dụng · Esc huỷ{RESET}")
            return ["   ".join(out), prompt]
        keys = KEYS + " · thác phổ: mỗi dòng 0.2 s, mới nhất ở trên"
        return ["   ".join(out), f"{DIM}{clip_text(keys, w)}{RESET}"]

    def draw(self) -> None:
        w, h = self.size
        if w < 40 or h < 14:
            if self.prev[:1] != ["small"]:
                sys.stdout.write("\x1b[H\x1b[2J Cửa sổ terminal quá nhỏ (cần ≥ 40×14)")
                self.prev = ["small"] + [None] * (h - 1)
            sys.stdout.flush()
            return
        wf, scroll = self.waterfall()
        lines = self.header() + self.bars() + [self.axis()] + wf + self.footer()
        out = []
        if scroll:  # cuộn vùng thác phổ xuống bằng lệnh terminal → chỉ phải vẽ dòng mới
            top, bot = self.wf_row0 + 1, self.wf_row0 + self.wf_h
            out.append(f"{RESET}\x1b[{top};{bot}r\x1b[{top};1H" + "\x1bM" * scroll + "\x1b[r")
            r0 = self.wf_row0
            self.prev[r0 + scroll: r0 + self.wf_h] = self.prev[r0: r0 + self.wf_h - scroll]
            self.prev[r0: r0 + scroll] = [None] * scroll
        for i, line in enumerate(lines[:h]):
            if self.prev[i] != line:
                out.append(f"\x1b[{i + 1};1H{line}\x1b[K")
                self.prev[i] = line
        if out:
            sys.stdout.write("".join(out))
            sys.stdout.flush()


def read_keys(fd: int, timeout: float) -> bytes:
    r, _, _ = select.select([fd], [], [], max(0.0, timeout))
    return os.read(fd, 64) if r else b""


ARROWS = {b"\x1b[A": "up", b"\x1b[B": "down", b"\x1b[C": "right", b"\x1b[D": "left",
          b"\x1bOA": "up", b"\x1bOB": "down", b"\x1bOC": "right", b"\x1bOD": "left"}


def set_band(e: Engine, scr: Screen, text: str) -> None:
    try:
        rng = parse_band(text)
    except ValueError as err:
        scr.flash = (f"⚠ Không hiểu dải \"{text}\": {err}", time.monotonic() + 4)
        return
    shift = bool(e.band and e.band.shift)
    e.band = make_band(e.tracks, *rng, shift) if rng else None


def type_key(data: bytes, i: int, e: Engine, scr: Screen) -> int:
    """Đang gõ dải lọc: nhận số, '.', '-', 'k'; Enter áp dụng, Esc/q huỷ. Trả về vị trí đọc tiếp."""
    if data[i:i + 3] in ARROWS:  # phím mũi tên khi đang gõ → huỷ, nuốt cả chuỗi escape
        scr.typing = None
        return i + 3
    ch = data[i:i + 1]
    if ch in (b"\r", b"\n"):
        set_band(e, scr, scr.typing)
        scr.typing = None
    elif ch in (b"\x1b", b"q", b"Q"):
        scr.typing = None
    elif ch in (b"\x7f", b"\x08"):
        scr.typing = scr.typing[:-1]
    elif ch and ch in b"0123456789.-kK" and len(scr.typing) < 12:
        scr.typing += ch.decode()
    return i + 1


def handle_keys(data: bytes, e: Engine, scr: Screen) -> bool:
    """Xử lý phím; trả về False khi thoát."""
    i = 0
    while i < len(data):
        if data[i:i + 1] == b"\x03":  # Ctrl-C luôn thoát
            return False
        if scr.typing is not None:
            i = type_key(data, i, e, scr)
            continue
        if (key := ARROWS.get(data[i:i + 3])) is not None:
            i += 3
            if key == "right":
                e.seek(5)
            elif key == "left":
                e.seek(-5)
            elif key == "up":
                e.vol = min(1.0, round(e.vol + 0.1, 2))
            else:
                e.vol = max(0.0, round(e.vol - 0.1, 2))
            continue
        ch = data[i:i + 1]
        i += 1
        if ch in (b"q", b"Q", b"\x03") or (ch == b"\x1b" and i == len(data)):  # Esc đứng một mình
            return False
        if ch == b" ":
            e.toggle_pause()
        elif ch == b"\t":
            e.want = (e.want + 1) % len(e.tracks)
        elif ch.isdigit() and 0 < int(ch) <= len(e.tracks):
            e.want = int(ch) - 1
        elif ch in (b"l", b"L"):
            scr.log = not scr.log
            scr.set_scale()
        elif ch in (b"f", b"F"):
            scr.typing = ""  # các byte sau (gõ/dán nhanh) đi vào ô nhập ở vòng lặp kế
        elif ch in (b"s", b"S"):
            if e.band is None:
                scr.flash = ("Bấm f để chọn dải lọc trước (vd 20 = trên 20 kHz), rồi s để dịch xuống",
                             time.monotonic() + 4)
            elif e.band.lo < 2 * SHIFT_TO:
                scr.flash = ("Dải này đã nằm ở vùng nghe được, không cần dịch xuống", time.monotonic() + 4)
            else:
                e.band = make_band(e.tracks, e.band.lo, e.band.hi, not e.band.shift)
    return True


def run(tracks: list[Track], band: tuple[float, float] | None = None, shift: bool = False) -> None:
    for i, t in enumerate(tracks):
        t.rgb = TRACK_RGB[i % len(TRACK_RGB)]
    e = Engine(tracks)
    if band:
        e.band = make_band(tracks, *band, shift)
    scr = Screen(e)
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    # màn hình phụ · ẩn con trỏ · tắt tự xuống dòng (dòng dài bị cắt thay vì làm vỡ bố cục)
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l")
    try:
        tty.setcbreak(fd)
        e.start()
        last = time.monotonic()
        while True:
            now = time.monotonic()
            dt, last = now - last, now
            e.tick()
            scr.layout()
            scr.update(dt)
            scr.draw()
            if not handle_keys(read_keys(fd, 1 / FPS - (time.monotonic() - now)), e, scr):
                break
    except KeyboardInterrupt:
        pass
    finally:
        e.stop()
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[0m\x1b[r\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
