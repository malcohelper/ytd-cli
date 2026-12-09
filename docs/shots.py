"""Chụp ảnh / quay GIF terminal THẬT của ytd cho README.

Chạy ytd trong một pty, đọc màn hình bằng pyte rồi vẽ ra PNG/GIF — không dựng tay.

    uv run --no-project --with pyte --with pillow python docs/shots.py [tên cảnh ...]

Cần: file nhạc trong ./downloads, ffmpeg (để ghép GIF).
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import pty
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
from functools import lru_cache
from pathlib import Path

import pyte
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs"
YTD = ROOT / ".venv" / "bin" / "ytd"
# bản Upscale của bài demo: tên mới " [upscaled]", file tạo trước đó có thể còn tên cũ " [AI upscaled]"
UP = next((s for s in (" [upscaled]", " [AI upscaled]")
           if (ROOT / "downloads" / f"Chiếc Khăn Piêu (Live) [Wdr64FNKzUk]{s}.flac").exists()), " [upscaled]")

# ---------- vẽ ----------
FONTS = ["/System/Library/Fonts/SFNSMono.ttf", "/System/Library/Fonts/Menlo.ttc",
         "/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/Apple Symbols.ttf"]
BG, FG = (24, 24, 32), (220, 222, 228)
ANSI = {  # bảng màu kiểu One Dark
    "black": (40, 44, 52), "red": (232, 108, 117), "green": (152, 195, 121), "brown": (229, 192, 123),
    "yellow": (229, 192, 123), "blue": (97, 175, 239), "magenta": (198, 120, 221), "cyan": (86, 182, 194),
    "white": (200, 204, 212), "brightblack": (110, 116, 130), "brightred": (240, 130, 140),
    "brightgreen": (170, 215, 140), "brightyellow": (240, 210, 140), "brightblue": (120, 190, 250),
    "brightmagenta": (215, 140, 235), "brightcyan": (110, 200, 210), "brightwhite": (255, 255, 255),
}


# ký tự khung: (lên, xuống, trái, phải, độ dày)
BOX = {}
for chars, w in (("─│┌┐└┘├┤┬┴┼╭╮╰╯", 1), ("━┃┏┓┗┛┣┫┳┻╋", 2)):
    for ch, arms in zip(chars, ["0011", "1100", "0101", "0110", "1001", "1010", "1101", "1110", "0111", "1011",
                                "1111", "0101", "0110", "1001", "1010"]):
        BOX[ch] = tuple(a == "1" for a in arms) + (w,)
for ch, arms in {"┡": "1101", "┩": "1110", "╇": "1111", "┢": "1101", "┪": "1110"}.items():
    BOX[ch] = tuple(a == "1" for a in arms) + (2,)


def color(c: str, default: tuple) -> tuple:
    if c == "default":
        return default
    if c in ANSI:
        return ANSI[c]
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return default


class Painter:
    def __init__(self, size: int):
        self.size = size
        self.fonts = [self._load(p) for p in FONTS]
        self.bold = self._load(FONTS[0], bold=True)
        from fontTools.ttLib import TTCollection, TTFont
        self.cmaps = []
        for p in FONTS:
            f = TTCollection(p).fonts[0] if p.endswith(".ttc") else TTFont(p)
            self.cmaps.append(set(f.getBestCmap()))
        self.cw = round(self.fonts[0].getlength("M"))
        self.ch = round(size * 1.32)

    def _load(self, path: str, bold: bool = False):
        f = ImageFont.truetype(path, self.size)
        if bold:
            try:
                f.set_variation_by_name("Semibold")
            except Exception:
                pass
        return f

    @lru_cache(maxsize=4096)
    def font_for(self, ch: str, bold: bool):
        o = ord(ch)
        for f, cm in zip(self.fonts, self.cmaps):
            if o in cm:
                return self.bold if (bold and f is self.fonts[0]) else f
        return self.fonts[0]

    def cell(self, d: ImageDraw.ImageDraw, x: int, y: int, ch: str, fg: tuple, bg: tuple, bold: bool) -> None:
        cw, chh = self.cw, self.ch
        d.rectangle([x, y, x + cw - 1, y + chh - 1], fill=bg)
        if ch in (" ", ""):
            return
        o = ord(ch[0])
        if 0x2581 <= o <= 0x2588:  # ▁..█ — vẽ khối cho khít, không hở dòng
            h = round(chh * (o - 0x2580) / 8)
            d.rectangle([x, y + chh - h, x + cw - 1, y + chh - 1], fill=fg)
            return
        if ch == "▀":
            d.rectangle([x, y, x + cw - 1, y + chh // 2 - 1], fill=fg)
            return
        if ch == "▔":
            d.rectangle([x, y, x + cw - 1, y + max(1, chh // 8) - 1], fill=fg)
            return
        if ch in BOX:
            self.box(d, x, y, ch, fg)
            return
        f = self.font_for(ch[0], bold)
        d.text((x, y + (chh - self.size) // 2 - 1), ch, font=f, fill=fg)

    def box(self, d: ImageDraw.ImageDraw, x: int, y: int, ch: str, fg: tuple) -> None:
        """Vẽ ký tự khung bằng đoạn thẳng cho liền nét giữa các ô."""
        up, down, left, right, w = BOX[ch]
        cw, chh = self.cw, self.ch
        t = max(1, round(self.size / 13)) * w
        cx, cy = x + cw // 2, y + chh // 2
        hy0, vx0 = cy - t // 2, cx - t // 2
        if ch in "╭╮╰╯":
            r = cw // 2
            ox, oy = cx + (r if right else -r), cy + (r if down else -r)
            start = {"╭": 180, "╮": 270, "╰": 90, "╯": 0}[ch]
            d.arc([ox - r, oy - r, ox + r, oy + r], start, start + 90, fill=fg, width=t)
            if right and x + cw - 1 > ox:
                d.rectangle([ox, hy0, x + cw - 1, hy0 + t - 1], fill=fg)
            if left and ox > x:
                d.rectangle([x, hy0, ox, hy0 + t - 1], fill=fg)
            if down and y + chh - 1 > oy:
                d.rectangle([vx0, oy, vx0 + t - 1, y + chh - 1], fill=fg)
            if up and oy > y:
                d.rectangle([vx0, y, vx0 + t - 1, oy], fill=fg)
            return
        if left:
            d.rectangle([x, hy0, vx0 + t - 1, hy0 + t - 1], fill=fg)
        if right:
            d.rectangle([vx0, hy0, x + cw - 1, hy0 + t - 1], fill=fg)
        if up:
            d.rectangle([vx0, y, vx0 + t - 1, hy0 + t - 1], fill=fg)
        if down:
            d.rectangle([vx0, hy0, vx0 + t - 1, y + chh - 1], fill=fg)

    def screen(self, scr: pyte.Screen, rows: int | None = None, cursor: bool = True) -> Image.Image:
        rows = rows or scr.lines
        img = Image.new("RGB", (scr.columns * self.cw, rows * self.ch), BG)
        d = ImageDraw.Draw(img)
        for r in range(rows):
            line = scr.buffer[r]
            for c in range(scr.columns):
                a = line[c]
                if a.data == "":  # nửa sau của ký tự rộng
                    continue
                fg, bg = color(a.fg, FG), color(a.bg, BG)
                if a.reverse:
                    fg, bg = bg, fg
                if a.fg in ANSI and a.bold and not a.fg.startswith("bright"):
                    fg = ANSI.get("bright" + a.fg, fg)
                self.cell(d, c * self.cw, r * self.ch, a.data, fg, bg, a.bold)
        cur = scr.cursor
        if cursor and not cur.hidden and cur.y < rows:
            d.rectangle([cur.x * self.cw, cur.y * self.ch, cur.x * self.cw + self.cw - 1,
                         cur.y * self.ch + self.ch - 1], fill=(200, 200, 210))
        return img


def window(img: Image.Image, title: str, scale: float) -> Image.Image:
    """Đóng khung kiểu cửa sổ terminal macOS."""
    pad, bar, rad = round(18 * scale), round(34 * scale), round(12 * scale)
    w, h = img.width + 2 * pad, img.height + pad + bar
    margin = round(28 * scale)
    out = Image.new("RGB", (w + 2 * margin, h + 2 * margin), (255, 255, 255))
    # nền ngoài trong suốt thì GitHub dark/light đều đẹp
    out = out.convert("RGBA")
    out.putalpha(0)
    sh = Image.new("RGBA", out.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([margin, margin + round(6 * scale), margin + w, margin + h + round(6 * scale)],
                                         rad, fill=(0, 0, 0, 90))
    from PIL import ImageFilter
    sh = sh.filter(ImageFilter.GaussianBlur(round(12 * scale)))
    out = Image.alpha_composite(out, sh)
    d = ImageDraw.Draw(out)
    d.rounded_rectangle([margin, margin, margin + w, margin + h], rad, fill=BG + (255,),
                        outline=(60, 62, 75, 255), width=max(1, round(scale)))
    d.rounded_rectangle([margin, margin, margin + w, margin + bar], rad, fill=(36, 37, 48, 255))
    d.rectangle([margin, margin + bar - rad, margin + w, margin + bar], fill=(36, 37, 48, 255))
    for i, c in enumerate([(255, 95, 87), (254, 188, 46), (40, 200, 64)]):
        cx, cy, r = margin + round((20 + i * 20) * scale), margin + bar // 2, round(6 * scale)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c + (255,))
    f = ImageFont.truetype(FONTS[0], round(13 * scale))
    d.text((margin + w // 2, margin + bar // 2), title, font=f, fill=(150, 152, 165, 255), anchor="mm")
    out.paste(img, (margin + pad, margin + bar))
    return out


# ---------- terminal ----------
class Term:
    def __init__(self, cmd: list[str], cols: int, rows: int, home: Path, extra_env: dict | None = None):
        self.cols, self.rows = cols, rows
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.ByteStream(self.screen)
        pid, fd = pty.fork()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            os.environ.update(HOME=str(home), TERM="xterm-256color", COLORTERM="truecolor",
                              PROMPT_TOOLKIT_NO_CPR="1", YTD_NO_AUDIO="quiet", LANG="en_US.UTF-8",
                              COLUMNS=str(cols), LINES=str(rows), **(extra_env or {}))
            os.environ.pop("NO_COLOR", None)
            os.chdir(home)
            os.execv(cmd[0], cmd)
        self.pid, self.fd = pid, fd
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.alive = True

    def pump(self, sec: float, tick=None, fps: float = 10) -> None:
        end = time.time() + sec
        nxt = time.time()
        while time.time() < end and self.alive:
            r, _, _ = select.select([self.fd], [], [], 0.01)
            if r:
                try:
                    data = os.read(self.fd, 1 << 16)
                except OSError:
                    data = b""
                if not data:
                    self.alive = False
                    break
                self.feed(data)
            if tick and time.time() >= nxt:
                tick()
                nxt += 1 / fps
        if tick and not self.alive:
            tick()

    def feed(self, data: bytes) -> None:
        """pyte không có màn hình phụ (?1049) — tự giả lập để thoát player thì màn hình cũ quay lại."""
        for part in re.split(rb"(\x1b\[\?1049[hl])", data):
            scr = self.screen
            if part == b"\x1b[?1049h":
                self.saved = (copy.deepcopy(scr.buffer), scr.cursor.x, scr.cursor.y)
                scr.erase_in_display(2)
            elif part == b"\x1b[?1049l" and getattr(self, "saved", None):
                buf, x, y = self.saved
                scr.buffer.clear()
                scr.buffer.update(buf)
                scr.cursor.x, scr.cursor.y = x, y
                scr.dirty.update(range(scr.lines))
                self.saved = None
            elif part:
                self.stream.feed(part)

    def send(self, keys: str) -> None:
        os.write(self.fd, keys.encode())

    def wait_for(self, text: str, timeout: float = 30, tick=None) -> None:
        end = time.time() + timeout
        while True:
            if any(text in self.text_line(r) for r in range(self.rows)):
                return
            if not self.alive or time.time() > end:
                raise TimeoutError(f"không thấy “{text}” trên màn hình:\n" +
                                   "\n".join(self.text_line(r) for r in range(self.rows)))
            self.pump(0.1, tick)

    def text_line(self, r: int) -> str:
        return "".join(self.screen.buffer[r][c].data for c in range(self.cols)).rstrip()

    def used_rows(self) -> int:
        return max((r + 1 for r in range(self.rows) if self.text_line(r).strip()), default=1)

    def close(self) -> None:
        try:
            os.kill(self.pid, 9)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)


class Recorder:
    """Gom khung hình với nhịp cố định để ghép GIF."""

    def __init__(self, term: Term, painter: Painter, fps: float = 10):
        self.term, self.p, self.fps, self.frames = term, painter, fps, []

    def tick(self) -> None:
        self.frames.append(self.p.screen(self.term.screen))

    def wait(self, sec: float) -> None:
        self.term.pump(sec, self.tick, self.fps)

    def type(self, text: str, cps: float = 14) -> None:
        for ch in text:
            self.term.send(ch)
            self.wait(1 / cps)

    def save(self, path: Path, title: str, scale: float, gif_scale: float = 1, webm: Path | None = None) -> None:
        """Ghép GIF (thu nhỏ theo gif_scale) và tuỳ chọn WebM (VP9, độ phân giải đầy đủ) từ cùng một bộ khung."""
        margin = round(28 * scale)
        with tempfile.TemporaryDirectory() as tmp:
            for i, f in enumerate(self.frames):
                win = window(f, title, scale)
                win.convert("RGB").save(f"{tmp}/{i:05d}.png")
                if webm:  # video không có nền trong suốt: cắt sát khung cửa sổ, góc bo nằm trên nền đen
                    v = Image.alpha_composite(Image.new("RGBA", win.size, (0, 0, 0, 255)), win)
                    v.crop((margin, margin, win.width - margin, win.height - margin)).convert("RGB").save(
                        f"{tmp}/v{i:05d}.png")
            src = ["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(self.fps)]
            subprocess.run(
                src + ["-i", f"{tmp}/%05d.png", "-vf",
                       f"scale=iw*{gif_scale}:-1:flags=lanczos,split[a][b];"
                       "[a]palettegen=max_colors=192:stats_mode=diff[p];"
                       "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                       str(path)], check=True)
            if webm:
                subprocess.run(
                    src + ["-i", f"{tmp}/v%05d.png", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                           "-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-pix_fmt", "yuv420p",
                           "-row-mt", "1", "-deadline", "good", "-cpu-used", "2", "-an", str(webm)], check=True)
                # MP4 H.264 cho Safari cũ; poster = khung nghe A/B (dùng cho <video poster> và ảnh chia sẻ)
                subprocess.run(
                    src + ["-i", f"{tmp}/v%05d.png", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                           "-c:v", "libx264", "-crf", "24", "-preset", "slow", "-tune", "animation",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", str(webm.with_suffix(".mp4"))],
                    check=True)
                poster = sorted(Path(tmp).glob("v*.png"))[int(len(self.frames) * 0.56)]
                Image.open(poster).save(webm.with_name(webm.stem + "-poster.png"), optimize=True)


# ---------- môi trường giả: HOME riêng, file nhạc thật ----------
def fake_home(hearing: dict | None = None) -> Path:
    home = Path(tempfile.mkdtemp(prefix="ytd-shots-"))
    (home / "Downloads").mkdir()
    (home / "Downloads" / "ytd").symlink_to(ROOT / "downloads")
    cfg = home / ".config" / "ytd"
    cfg.mkdir(parents=True)
    data: dict = {"download_dir": str(home / "Downloads" / "ytd")}  # không lộ đường dẫn repo
    if hearing:
        data["hearing"] = hearing
    (cfg / "config.json").write_text(json.dumps(data, ensure_ascii=False))
    return home


def still(term: Term, painter: Painter, path: Path, title: str, scale: float, rows: int | None = None,
          stop: str | None = None) -> None:
    """stop: cắt bỏ từ dòng chứa chữ này trở xuống (vd câu hỏi y/n ở cuối)."""
    if stop:
        rows = next((r for r in range(term.rows) if stop in term.text_line(r)), rows)
    rows = rows or term.used_rows() + 1
    leak = [term.text_line(r) for r in range(rows)
            if re.search(r"[’']s\b|/Users/|/home/", term.text_line(r))]
    if leak:
        raise SystemExit(f"✘ {path.name}: có thông tin cá nhân trên màn hình, không lưu:\n" + "\n".join(leak))
    img = painter.screen(term.screen, rows, cursor=False)
    window(img, title, scale).save(path, optimize=True)
    print("✔", path.relative_to(ROOT), img.size)


# ---------- các cảnh ----------
def files() -> dict[str, str]:
    """Số thứ tự trong /ls (mới nhất trước)."""
    fs = sorted((p for p in (ROOT / "downloads").iterdir() if p.suffix in (".opus", ".m4a", ".flac", ".mp3", ".webm")),
                key=lambda p: p.stat().st_mtime, reverse=True)
    return {p.name: str(i) for i, p in enumerate(fs, 1)}


def num(part: str) -> str:
    return next(n for name, n in files().items() if part in name)


def scene_demo() -> None:
    p = Painter(28)  # 2x: WebM nét, GIF thu nhỏ một nửa
    home = fake_home()
    t = Term([str(YTD)], 100, 32, home)
    rec = Recorder(t, p, fps=10)
    try:
        t.wait_for("gõ / để xem lệnh")
        rec.wait(1.2)
        rec.type("/")
        rec.wait(1.8)
        t.send("\x7f")
        rec.type("/ls\r")
        rec.wait(2.2)
        orig, ai = num("Piêu (Live) [Wdr64FNKzUk].opus"), num(f"Piêu (Live) [Wdr64FNKzUk]{UP}")
        rec.type(f"/play {orig} {ai}\r")
        t.wait_for("Tab", timeout=60, tick=rec.tick)
        rec.wait(3.5)
        t.send("\t")
        rec.wait(3)
        t.send("\t")
        rec.wait(0.8)
        t.send("f")
        rec.wait(0.6)
        rec.type("16", cps=5)
        rec.wait(0.4)
        t.send("\r")
        rec.wait(3.5)
        t.send("s")
        rec.wait(3.5)
        t.send("q")
        rec.wait(1.2)
    finally:
        t.close()
        shutil.rmtree(home, ignore_errors=True)
    rec.save(OUT / "demo.gif", "ytd", 2, gif_scale=0.5, webm=OUT / "demo.webm")
    print("✔ docs/demo.gif + .webm + .mp4 + -poster.png", len(rec.frames), "khung")


def scene_check() -> None:
    p = Painter(26)
    home = fake_home()
    t = Term([str(YTD), "check", str(ROOT / "downloads" / "Chiếc Khăn Piêu (Live) [Wdr64FNKzUk].opus")], 104, 70, home)
    try:
        t.pump(25)
        still(t, p, OUT / "check.png", "ytd check", 2, stop="Thử kéo phổ")
    finally:
        t.close()
        shutil.rmtree(home, ignore_errors=True)


def scene_compare() -> None:
    p = Painter(26)
    home = fake_home()
    d = ROOT / "downloads"
    t = Term([str(YTD), "compare", str(d / "Chiếc Khăn Piêu (Live) [Wdr64FNKzUk].opus"),
              str(d / f"Chiếc Khăn Piêu (Live) [Wdr64FNKzUk]{UP}.flac")], 104, 100, home)
    try:
        t.pump(40)
        still(t, p, OUT / "compare.png", "ytd compare", 2, stop="Nghe so sánh")
    finally:
        t.close()
        shutil.rmtree(home, ignore_errors=True)


def press_at(t: Term, unit: str, ok, timeout: float = 90) -> None:
    """Bấm Space khi tần số đang phát (dòng ♪ … kHz/Hz) thoả điều kiện ok(f)."""
    end = time.time() + timeout
    while time.time() < end:
        t.pump(0.05)
        for r in range(t.rows):
            m = re.search(r"♪\s+([\d.]+) " + unit + r"\b", t.text_line(r))
            if m and ok(float(m.group(1))):
                t.send(" ")
                t.pump(0.3)
                return
    raise TimeoutError(unit)


def scene_test() -> None:
    p = Painter(26)
    home = fake_home()
    # seed cố định: thứ tự trái/phải ngẫu nhiên trong app → cảnh lặp lại được
    # tên thiết bị thật thường có tên chủ máy ("…'s AirPods") → thay bằng tên chung, giữ nguyên kết nối/tần số
    boot = ("import random, sys; random.seed(1); sys.argv = ['ytd', 'test']\n"
            "from ytd import hearing\n"
            "_real = hearing.output_device\n"
            "def _anon():\n"
            "    d = _real()\n"
            "    if d: d.name = {'bluetooth': 'AirPods Pro', 'builtin': 'Loa MacBook'}.get(d.transport, 'Tai nghe')\n"
            "    return d\n"
            "hearing.output_device = _anon\n"
            "from ytd.cli import main; main()")
    t = Term([str(ROOT / ".venv" / "bin" / "python"), "-c", boot], 104, 60, home)
    try:
        t.wait_for("để bắt đầu")
        t.send("\r")
        t.wait_for("Enter: tiếp")
        t.pump(1.5)
        t.send("\r")
        t.wait_for("Lần 1/2")
        t.pump(1)
        t.send("t")
        t.wait_for("Lần 2/2")
        t.pump(1)
        t.send("p")
        press_at(t, "kHz", lambda f: f >= 17.2)           # lượt lên: hết nghe
        t.wait_for("BẮT ĐẦU nghe thấy")
        press_at(t, "kHz", lambda f: f <= 17.0)           # lượt xuống: bắt đầu nghe
        t.wait_for("4/4")
        press_at(t, "Hz", lambda f: f <= 28)              # âm trầm: hết nghe
        t.wait_for("trầm dần lên từ dưới")
        press_at(t, "Hz", lambda f: f >= 30)
        t.wait_for("Đã lưu kết quả", timeout=30)
        t.pump(0.5)
        still(t, p, OUT / "test.png", "ytd test", 2)
    finally:
        t.close()
        shutil.rmtree(home, ignore_errors=True)


SCENES = {"demo": scene_demo, "check": scene_check, "compare": scene_compare, "test": scene_test}

if __name__ == "__main__":
    for name in sys.argv[1:] or SCENES:
        SCENES[name]()
