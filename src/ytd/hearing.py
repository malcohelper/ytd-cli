"""ytd test — kiểm tra tai nghe / loa đang phát: thiết bị gì, kênh trái-phải, nghe được từ bao nhiêu Hz tới bao nhiêu kHz.

Kết quả là của CẢ CHUỖI: tai bạn + tai nghe/loa + đường truyền (Bluetooth nén lại). Lưu theo tên thiết bị
vào ~/.config/ytd/config.json để `ytd play` biết lúc nào nên gợi ý dịch dải xuống.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import select
import subprocess
import sys
import termios
import threading
import time
import tty
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np

CONFIG_PATH = Path.home() / ".config" / "ytd" / "config.json"
LEVEL_DB = -18.0  # mức âm thử (dBFS) — giữ cố định, người dùng chỉnh âm lượng máy ở bước hiệu chỉnh

TRANSPORT = {
    "bluetooth": "Bluetooth", "bluetooth_le": "Bluetooth", "builtin": "Có sẵn trong máy", "usb": "USB",
    "hdmi": "HDMI", "displayport": "DisplayPort", "airplay": "AirPlay", "virtual": "Ảo (phần mềm)",
    "thunderbolt": "Thunderbolt", "aggregate": "Gộp nhiều thiết bị",
}


# ───────────────────────────── thiết bị ─────────────────────────────

@dataclass
class Device:
    name: str
    srate: float
    channels: int
    transport: str = ""          # khoá trong TRANSPORT, "" nếu không rõ
    mic_same: bool = False       # micro mặc định cũng là thiết bị Bluetooth này
    latency: float = 0.0

    @property
    def kind(self) -> str:
        return TRANSPORT.get(self.transport, "không rõ")

    @property
    def top(self) -> float:
        """Tần số cao nhất thiết bị phát được (Nyquist)."""
        return self.srate / 2


def _profiler() -> list[dict]:
    if sys.platform != "darwin":
        return []
    try:
        out = subprocess.run(["system_profiler", "SPAudioDataType", "-json"], capture_output=True, text=True,
                             timeout=8).stdout
        return json.loads(out)["SPAudioDataType"][0]["_items"]
    except Exception:
        return []


def output_device() -> Device | None:
    try:
        import sounddevice as sd
        d = sd.query_devices(kind="output")
    except Exception:
        return None
    dev = Device(d["name"], float(d["default_samplerate"]), int(d["max_output_channels"]),
                 latency=float(d["default_low_output_latency"]))
    items = _profiler()
    out = next((i for i in items if i.get("coreaudio_default_audio_output_device") == "spaudio_yes"), None)
    if out:
        dev.transport = out.get("coreaudio_device_transport", "").removeprefix("coreaudio_device_type_")
        dev.srate = float(out.get("coreaudio_device_srate", dev.srate))
        mic = next((i for i in items if i.get("coreaudio_default_audio_input_device") == "spaudio_yes"), None)
        dev.mic_same = bool(mic and mic.get("_name") == out.get("_name") and dev.transport.startswith("bluetooth"))
    return dev


def device_notes(dev: Device) -> list[tuple[str, str]]:
    """(mức độ, lời khuyên) — mức: 'warn' | 'info'."""
    notes = []
    bt = dev.transport.startswith("bluetooth")
    if bt and dev.srate <= 24000:
        notes.append(("warn", f"Tai nghe đang ở CHẾ ĐỘ GỌI ĐIỆN ({dev.srate / 1000:g} kHz) — có app đang dùng micro "
                              f"của nó, âm thanh chỉ còn tới ~{dev.top / 1000:g} kHz. Tắt app gọi điện / đổi micro "
                              f"rồi đo lại."))
    if dev.mic_same:
        notes.append(("warn", "Micro mặc định đang là chính tai nghe Bluetooth này: app nào mở micro (Teams, Zoom, "
                              "Meet, Discord…) sẽ ép tai nghe sang chế độ gọi điện, nhạc tụt xuống chỉ còn ~8–12 kHz. "
                              "Nên đổi micro mặc định sang micro của máy: Cài đặt hệ thống → Âm thanh → Đầu vào."))
    if bt:
        notes.append(("info", "Bluetooth luôn nén lại âm thanh (AAC/SBC…) trước khi gửi sang tai nghe — dù file là "
                              "lossless, vùng tần số cao vẫn có thể bị bộ nén cắt bớt. Kết quả đo dưới đây là của cả "
                              "chuỗi tai + tai nghe + Bluetooth."))
    if dev.transport == "builtin" and "speaker" in dev.name.lower():
        notes.append(("info", "Loa laptop rất nhỏ: thường gần như không phát được tiếng trầm dưới ~100–150 Hz."))
    if dev.transport == "airplay":
        notes.append(("info", "AirPlay truyền lossless (ALAC 44.1 kHz) nhưng trễ ~2 giây — bấm phím sẽ bị muộn, "
                              "kết quả kém chính xác."))
    notes.append(("info", f"Thiết bị chạy ở {dev.srate / 1000:g} kHz lấy mẫu → phát tối đa {dev.top / 1000:g} kHz."))
    return notes


# ───────────────────────────── kết quả đã lưu ─────────────────────────────

def _config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {}


def save_result(device: str, result: dict) -> None:
    cfg = _config()
    cfg.setdefault("hearing", {})[device] = result
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))


def saved_result(device: str | None = None) -> tuple[str, dict] | None:
    """Kết quả đo của thiết bị đang phát (mặc định) — (tên thiết bị, {hi, lo, date, ...})."""
    if device is None:
        try:
            import sounddevice as sd
            device = sd.query_devices(kind="output")["name"]
        except Exception:
            return None
    r = _config().get("hearing", {}).get(device)
    return (device, r) if r else None


# ───────────────────────────── bộ phát âm thử ─────────────────────────────

@dataclass(frozen=True)
class Pulse:
    on: float      # giây có tiếng
    off: float     # giây im
    ramp: float    # giây vào/ra mềm — đủ dài để không gây tiếng "tách" (tiếng tách có mọi tần số → nghe được
                   # cả khi âm thử đã vượt ngưỡng nghe, làm sai kết quả)


BEEP = Pulse(0.30, 0.30, 0.03)
HIGH = Pulse(0.35, 0.20, 0.05)
LOW = Pulse(0.60, 0.30, 0.12)


@dataclass
class Tone:
    """Phát chuỗi tiếng bíp; tần số/kênh/nhịp chỉ đổi ở đầu mỗi tiếng bíp (lúc đang im) → không bao giờ tách."""
    sr: float
    freqs: list[float] = field(default_factory=lambda: [1000.0])
    left: bool = True
    right: bool = True
    pulse: Pulse = BEEP
    loop: bool = True              # hết danh sách thì lặp lại tần số cuối
    level: float = 10 ** (LEVEL_DB / 20)
    # trạng thái trong callback
    idx: int = -1                  # tiếng bíp thứ mấy (trong freqs) đang phát
    done: bool = False             # đã phát hết danh sách (loop=False)
    history: list[tuple[float, float]] = field(default_factory=list)  # (thời điểm tới tai, tần số)
    latency: float = 0.0
    _k: int = 0
    _env: np.ndarray | None = None
    _cur: tuple = ()
    _phase: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def set(self, freqs: list[float], *, left=True, right=True, pulse: Pulse | None = None, loop=True) -> None:
        with self._lock:
            self.freqs, self.left, self.right, self.loop = list(freqs), left, right, loop
            self.pulse = pulse or self.pulse
            self.idx, self.done = -1, False
            self.history = []

    def _latch(self) -> None:
        p = self.pulse
        n_on, n_off, n_r = int(p.on * self.sr), int(p.off * self.sr), max(1, int(p.ramp * self.sr))
        env = np.zeros(n_on + n_off, np.float32)
        env[:n_on] = 1.0
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n_r, dtype=np.float32))
        env[:n_r], env[n_on - n_r:n_on] = ramp, ramp[::-1]
        self._env = env
        if self.idx + 1 < len(self.freqs):
            self.idx += 1
        elif not self.loop:
            self.done = True
        f = 0.0 if self.done else self.freqs[self.idx]
        self._cur = (f, self.left, self.right)
        self._phase = 0.0

    def render(self, frames: int, now: float) -> np.ndarray:
        out = np.zeros((frames, 2), np.float32)
        with self._lock:
            i = 0
            while i < frames:
                if self._k == 0:
                    self._latch()
                    if not self.done:
                        self.history.append((now + self.latency + i / self.sr, self._cur[0]))
                n = min(frames - i, len(self._env) - self._k)
                f, l, r = self._cur
                if f > 0:
                    t = np.arange(n) * (f / self.sr) + self._phase
                    self._phase = float((self._phase + n * f / self.sr) % 1.0)
                    y = (np.sin(2 * np.pi * t) * self._env[self._k:self._k + n] * self.level).astype(np.float32)
                    if l:
                        out[i:i + n, 0] = y
                    if r:
                        out[i:i + n, 1] = y
                self._k = (self._k + n) % len(self._env)
                i += n
        return out

    def heard_at(self, t: float) -> float | None:
        """Tần số của tiếng bíp đang tới tai lúc t (đã trừ độ trễ thiết bị)."""
        with self._lock:
            past = [f for ts, f in self.history if ts <= t]
            return past[-1] if past else (self.history[0][1] if self.history else None)


class Output:
    """Luồng phát; YTD_NO_AUDIO=1 → chạy giả (để test) theo đồng hồ thật, không ra tiếng."""

    def __init__(self, tone: Tone):
        self.tone, self.stream, self.error = tone, None, None
        self._fake = None

    def __enter__(self):
        if not os.environ.get("YTD_NO_AUDIO"):
            try:
                import sounddevice as sd

                def cb(out, frames, t, status):
                    out[:] = self.tone.render(frames, time.monotonic())
                self.stream = sd.OutputStream(samplerate=self.tone.sr, channels=2, dtype="float32", callback=cb)
                self.stream.start()
                self.tone.latency = float(self.stream.latency)
                return self
            except Exception as e:
                self.error = str(e)
        self._stop = False

        def fake():
            t0, done = time.monotonic(), 0
            while not self._stop:
                time.sleep(0.01)
                now = time.monotonic()
                n = int((now - t0) * self.tone.sr) - done
                self.tone.render(n, now)
                done += n
        self._fake = threading.Thread(target=fake, daemon=True)
        self._fake.start()
        return self

    def __exit__(self, *exc):
        if self.stream:
            self.stream.stop()
            self.stream.close()
        if self._fake:
            self._stop = True
            self._fake.join()


# ───────────────────────────── giao diện ─────────────────────────────

class Quit(Exception):
    pass


class Skip(Exception):
    pass


B, D, R, Y, G, C, M = "\x1b[1m", "\x1b[2m", "\x1b[0m", "\x1b[33m", "\x1b[32m", "\x1b[36m", "\x1b[35m"


def width() -> int:
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 100


def say(text: str = "") -> None:
    sys.stdout.write("\r\x1b[K" + text + "\n")
    sys.stdout.flush()


def status(text: str) -> None:
    """Dòng trạng thái cập nhật tại chỗ (cắt cho vừa màn hình để không xuống dòng)."""
    room, out = width() - 1, []
    for part in re.split(r"(\x1b\[[0-9;?]*[A-Za-z])", text):
        if part.startswith("\x1b"):
            out.append(part)
        elif room > 0:
            out.append(part[:room])
            room -= len(part[:room])
    sys.stdout.write("\r\x1b[K" + "".join(out) + R)
    sys.stdout.flush()


def key(timeout: float) -> str | None:
    fd = sys.stdin.fileno()
    r, _, _ = select.select([fd], [], [], timeout)
    if not r:
        return None
    ch = os.read(fd, 16).decode(errors="ignore")
    if ch == "\x1b" or ch[:1] in ("\x03", "q", "Q"):  # Esc đứng một mình (không phải phím mũi tên)
        raise Quit
    return None if ch.startswith("\x1b") else ch[:1].lower()


def wait_keys(valid: str, show) -> tuple[str, float]:
    """Chờ 1 phím trong `valid`, vừa chờ vừa vẽ lại dòng trạng thái; trả (phím, thời điểm bấm)."""
    while True:
        status(show())
        k = key(0.05)
        if k and k in valid:
            return k, time.monotonic()


def khz(f: float) -> str:
    return f"{f / 1000:.1f} kHz" if f >= 1000 else f"{f:.0f} Hz"


def gauge(f: float, lo: float, hi: float, n: int = 30) -> str:
    x = (math.log(f) - math.log(lo)) / (math.log(hi) - math.log(lo))
    k = max(0, min(n, round(x * n)))
    return f"{C}{'━' * k}{D}{'─' * (n - k)}{R}"


def sweep(a: float, b: float, per_octave: int) -> list[float]:
    n = max(1, round(abs(math.log2(b / a)) * per_octave))
    return [a * (b / a) ** (i / n) for i in range(n + 1)]


# ───────────────────────────── các bước đo ─────────────────────────────

def step_calibrate(tone: Tone) -> None:
    tone.set([1000.0], pulse=BEEP)
    say(f"{B}1/4 · Hiệu chỉnh âm lượng{R}")
    say("   Đang phát tiếng bíp 1 kHz ở cả hai bên. Chỉnh âm lượng MÁY sao cho nghe rõ nhưng dễ chịu (đừng to).")
    say(f"   {D}Từ giờ giữ nguyên âm lượng đó tới hết bài đo.{R}")
    wait_keys("\r\n", lambda: f"   {C}♪ 1 kHz{R}   {D}Enter: tiếp · q: thoát{R}")
    say(f"   {G}✓ xong{R}")


def step_channels(tone: Tone) -> str:
    say(f"\n{B}2/4 · Kênh trái / phải{R}")
    sides = random.sample(["trái", "phải"], 2)  # thứ tự ngẫu nhiên để không đoán trước được
    answers = {}
    for n, side in enumerate(sides, 1):
        tone.set([1000.0], left=side == "trái", right=side == "phải", pulse=BEEP)
        k, _ = wait_keys("tpckb", lambda: f"   Lần {n}/2 — tiếng bíp ở bên nào?  "
                                         f"{B}t{R} trái · {B}p{R} phải · {B}c{R} cả hai · {B}k{R} không nghe thấy")
        if k == "b":
            tone.set([], loop=False)
            say(f"   {D}đã bỏ qua{R}")
            return ""
        answers[side] = {"t": "trái", "p": "phải", "c": "cả hai", "k": "không nghe"}[k]
        say(f"   Lần {n}: phát bên {side} → bạn nghe {answers[side]}")
    tone.set([], loop=False)
    if all(answers[s] == s for s in answers):
        verdict = f"{G}✓ đúng: trái là trái, phải là phải{R}"
    elif answers["trái"] == "phải" and answers["phải"] == "trái":
        verdict = f"{Y}⚠ BỊ ĐẢO: hai bên ngược nhau (đeo ngược tai nghe? hoặc cài đặt cân bằng/đảo kênh){R}"
    elif all(a == "cả hai" for a in answers.values()):
        verdict = (f"{Y}⚠ nghe cả hai bên cho mọi kênh → đang ở chế độ MONO (Cài đặt hệ thống → Trợ năng → "
                   f"Âm thanh → Âm thanh mono) hoặc loa chỉ có một củ{R}")
    elif "không nghe" in answers.values():
        dead = [s for s, a in answers.items() if a == "không nghe"]
        verdict = f"{Y}⚠ không nghe thấy bên {', '.join(dead)} — tai nghe hỏng một bên, hoặc thanh cân bằng lệch hẳn{R}"
    else:
        said = " · ".join(f"phát bên {s} → nghe {a}" for s, a in answers.items())
        verdict = f"{Y}⚠ kết quả lẫn lộn ({said}) — thử lại cho chắc{R}"
    say("   " + verdict)
    return verdict


def limit_pass(tone: Tone, freqs: list[float], pulse: Pulse, prompt: str, rng: tuple[float, float]) -> float | None:
    """Phát lần lượt từng tần số; người nghe bấm Space → trả tần số đang tới tai lúc bấm. None nếu phát hết."""
    tone.set(freqs, pulse=pulse, loop=False)

    def show():
        if tone.done:
            return f"   {D}hết dải đo…{R}"
        f = tone.freqs[max(0, tone.idx)]
        return f"   {C}♪ {khz(f):>10}{R}  {gauge(f, *rng)}   {prompt}   {D}b: bỏ qua · q: thoát{R}"

    while True:
        status(show())
        k = key(0.05)
        if k == " ":
            return tone.heard_at(time.monotonic())
        if k == "b":
            raise Skip
        if tone.done:
            time.sleep(0.6)  # cho tiếng cuối kịp tới tai rồi mới coi là "hết"
            return None


def step_high(tone: Tone, dev_top: float) -> dict | None:
    top = min(dev_top - 300, 23_800)
    say(f"\n{B}3/4 · Nghe được tới bao nhiêu kHz (âm cao){R}")
    say("   Tiếng bíp sẽ cao dần. Bấm SPACE ngay khi KHÔNG CÒN nghe thấy nữa.")
    say(f"   {D}Đừng tăng âm lượng — tiếng rất cao để to có thể hại tai mà vẫn không nghe thấy.{R}")
    try:
        up = limit_pass(tone, sweep(10_000, top, 40), HIGH, f"{B}Space{R} khi hết nghe", (10_000, top))
        if up is None:
            say(f"   Lượt lên: vẫn nghe tới {khz(top)} — giới hạn của thiết bị")
            up = top
        else:
            say(f"   Lượt lên: hết nghe ở {B}{khz(up)}{R}")
        say("   Giờ tiếng bíp bắt đầu từ chỗ không nghe được và thấp dần. Bấm SPACE ngay khi BẮT ĐẦU nghe thấy.")
        start = min(top, up * 1.12)
        down = limit_pass(tone, sweep(start, 8_000, 40), HIGH, f"{B}Space{R} khi nghe thấy", (8_000, top))
        if down is None:
            say(f"   {Y}Lượt xuống: không bấm — bỏ qua lượt này{R}")
            down = up
        else:
            say(f"   Lượt xuống: bắt đầu nghe ở {B}{khz(down)}{R}")
    except Skip:
        say(f"   {D}đã bỏ qua{R}")
        return None
    finally:
        tone.set([], loop=False)
    hi = (up + down) / 2
    return {"hi": round(hi), "hi_spread": round(abs(up - down)), "hi_capped": up >= top}


def step_low(tone: Tone) -> dict | None:
    say(f"\n{B}4/4 · Trầm xuống được bao nhiêu Hz (âm trầm){R}")
    say("   Tiếng ù sẽ trầm dần. Bấm SPACE khi KHÔNG CÒN nghe (hoặc chỉ còn tiếng rè/lạch cạch chứ không còn tiếng ù).")
    say(f"   {D}Loa nhỏ ở tiếng rất trầm hay rè — tiếng rè là hài âm, không tính là nghe được.{R}")
    try:
        down = limit_pass(tone, sweep(250, 20, 6), LOW, f"{B}Space{R} khi hết nghe", (20, 250))
        if down is None:
            say(f"   Lượt xuống: vẫn nghe tới {khz(20)}")
            down = 20.0
        else:
            say(f"   Lượt xuống: hết nghe ở {B}{khz(down)}{R}")
        say("   Giờ tiếng ù trầm dần lên từ dưới. Bấm SPACE khi BẮT ĐẦU nghe thấy.")
        up = limit_pass(tone, sweep(max(20.0, down / 1.6), 250, 6), LOW, f"{B}Space{R} khi nghe thấy", (20, 250))
        if up is None:
            say(f"   {Y}Lượt lên: không bấm — bỏ qua lượt này{R}")
            up = down
        else:
            say(f"   Lượt lên: bắt đầu nghe ở {B}{khz(up)}{R}")
    except Skip:
        say(f"   {D}đã bỏ qua{R}")
        return None
    finally:
        tone.set([], loop=False)
    return {"lo": round(math.sqrt(up * down))}


# ───────────────────────────── đánh giá ─────────────────────────────

def judge_high(hi: float) -> str:
    if hi >= 19_000:
        return f"{G}rất rộng{R}"
    if hi >= 16_000:
        return f"{G}bình thường{R} (người trưởng thành thường 15–18 kHz)"
    if hi >= 13_000:
        return f"{Y}hơi hẹp{R} — có thể do tuổi, hoặc do tai nghe/Bluetooth; thử thiết bị khác để so"
    return f"{Y}hẹp{R} — nên thử lại bằng tai nghe có dây hoặc loa khác để xem do thiết bị hay do tai"


def judge_low(lo: float) -> str:
    if lo <= 30:
        return f"{G}xuống rất sâu{R}"
    if lo <= 60:
        return f"{G}tốt{R}"
    if lo <= 120:
        return f"{Y}trầm vừa phải{R} (thường gặp ở tai nghe nhỏ / loa bookshelf)"
    return f"{Y}thiếu trầm{R} (thường gặp ở loa laptop / loa điện thoại)"


def advice(hi: float) -> list[str]:
    out = []
    if hi < 16_000:
        out.append(f"Bạn không nghe được gì trên {khz(hi)} qua thiết bị này → bản AAC YouTube (cắt ở ~16 kHz) "
                   f"nghe {B}như nhau{R} với bản lossless hay bản Upscale. Tải Opus/AAC là đủ.")
    elif hi < 20_000:
        out.append(f"Bạn nghe được vùng 16–{hi / 1000:.0f} kHz mà AAC YouTube cắt mất → so A/B bản gốc với bản Upscale "
                   f"(ytd play a b, Tab) có thể nghe ra chút khác biệt ở tiếng hi-hat, tiếng xì.")
    else:
        out.append("Tai và thiết bị của bạn nghe rất rộng → khác biệt giữa bản AAC 16 kHz và bản đầy đủ có thể "
                   "nghe rõ, đáng để tìm bản chất lượng cao.")
    out.append(f"Trong ytd play: lọc dải trên {khz(hi)} (f → {hi / 1000:.0f}) thì phải bấm s để dịch xuống mới nghe được.")
    return out


# ───────────────────────────── chạy ─────────────────────────────

def run() -> None:
    dev = output_device()
    if dev is None:
        print("Không tìm thấy thiết bị phát âm thanh.")
        return
    say(f"{B}{C}Kiểm tra tai nghe / loa{R}")
    say(f"   Thiết bị đang phát: {B}{dev.name}{R}  ·  kết nối: {dev.kind}  ·  {dev.channels} kênh  ·  "
        f"trễ ~{dev.latency * 1000:.0f} ms")
    for lvl, text in device_notes(dev):
        say(f"   {Y + '⚠' if lvl == 'warn' else D + '•'} {text}{R}")
    if prev := saved_result(dev.name):
        r = prev[1]
        say(f"   {D}Lần đo trước ({r.get('date')}): nghe tới {khz(r['hi']) if r.get('hi') else '?'}"
            f"{', trầm tới ' + khz(r['lo']) if r.get('lo') else ''}{R}")
    say()
    say(f"   {Y}⚠ Trước khi bắt đầu: hạ âm lượng máy xuống ~30%. Tiếng thử là âm thuần, nghe chói hơn nhạc.{R}")
    say(f"   {D}Đây không phải kiểm tra thính lực y tế — kết quả gồm cả tai, tai nghe/loa và đường truyền.{R}")
    say(f"   {D}Cả bài đo ~2 phút: hiệu chỉnh → trái/phải → âm cao → âm trầm. Ở mỗi bước: b bỏ qua, q thoát.{R}")

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tone = Tone(sr=dev.srate if dev.srate >= 32000 else 48000)
    tone.set([], loop=False)
    result: dict = {}
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?25l")
        wait_keys("\r\n", lambda: f"   {B}Enter{R} để bắt đầu · q để thoát")
        say()
        with Output(tone) as out:
            if out.error:
                say(f"   {Y}⚠ không mở được âm thanh: {out.error}{R}")
            step_calibrate(tone)
            result["channels"] = step_channels(tone)
            if hi := step_high(tone, dev.top):
                result.update(hi)
            if lo := step_low(tone):
                result.update(lo)
    except Quit:
        say(f"\n   {D}Đã dừng.{R}")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write(R + "\x1b[?25h")
        sys.stdout.flush()

    if "hi" not in result and "lo" not in result:
        return
    say(f"\n{B}{C}Kết quả — {dev.name}{R}")
    if ch := result.get("channels"):
        say(f"   Trái / phải : {ch}")
    if "hi" in result:
        cap = f"  {D}(chạm giới hạn thiết bị {khz(dev.top)}){R}" if result["hi_capped"] else ""
        rough = (f"  {Y}(hai lượt lệch {result['hi_spread'] / 1000:.1f} kHz — nên đo lại){R}"
                 if result["hi_spread"] > 1500 else "")
        say(f"   Âm cao      : nghe tới {B}{khz(result['hi'])}{R} — {judge_high(result['hi'])}{cap}{rough}")
    if "lo" in result:
        say(f"   Âm trầm     : xuống tới {B}{khz(result['lo'])}{R} — {judge_low(result['lo'])}")
    if "hi" in result:
        say()
        for a in advice(result["hi"]):
            say(f"   → {a}")
    old_r = (saved_result(dev.name) or (None, {}))[1]
    keep = {k: v for k, v in {**old_r, **result}.items() if k in ("hi", "lo", "hi_spread")}
    save_result(dev.name, {**keep, "date": date.today().isoformat(), "transport": dev.transport})
    say(f"\n   {D}Đã lưu kết quả cho {dev.name} — ytd play sẽ dùng nó để gợi ý khi lọc dải cao.{R}")
