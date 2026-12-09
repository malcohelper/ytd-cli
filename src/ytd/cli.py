"""ytd — dán link YouTube, chọn option, tải về. Dùng yt-dlp làm thư viện."""

from __future__ import annotations

import json
import shlex
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import yt_dlp
from rich.color import Color
from rich.markup import escape
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.style import Style
from rich.table import Table
from rich.text import Text

from ytd import analyze, enhance

console = Console()
OUTTMPL = "%(title).150B [%(id)s].%(ext)s"
PLAYLIST_OUTTMPL = "%(playlist_title).80B/%(playlist_index)03d - %(title).120B [%(id)s].%(ext)s"


# ---------------------------------------------------------------- helpers

def js_runtimes() -> dict:
    """YouTube cần JS runtime để giải challenge; dùng cái nào có sẵn trên máy."""
    found = {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}
    return found or {"deno": {}}


# ---------------------------------------------------------------- cookie / Premium

CONFIG_PATH = Path.home() / ".config" / "ytd" / "config.json"
BROWSERS = {  # tên trong yt-dlp → app trên macOS (để biết máy có cài không)
    "chrome": "Google Chrome", "safari": "Safari", "firefox": "Firefox", "brave": "Brave Browser",
    "edge": "Microsoft Edge", "arc": None, "vivaldi": "Vivaldi", "opera": "Opera", "chromium": "Chromium",
}
PREMIUM_AUDIO = {"774": "Opus ~256k (Premium)", "141": "AAC 256k (Premium)"}


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))


def default_download_dir() -> Path:
    """Thư mục lưu: theo cấu hình (/dir) → nếu chạy từ mã nguồn thì <repo>/downloads → ~/Downloads/ytd."""
    if d := load_config().get("download_dir"):
        return Path(d).expanduser()
    repo = Path(__file__).resolve().parents[2]
    if (repo / "pyproject.toml").exists() and (repo / "src" / "ytd").is_dir():
        return repo / "downloads"
    return Path.home() / "Downloads" / "ytd"


DOWNLOAD_DIR = default_download_dir()  # /dir đổi được lúc đang chạy (gán lại biến này)


def cookie_browser() -> str | None:
    return load_config().get("cookies_browser")


def cookie_opts() -> dict:
    """Dùng cookie của trình duyệt đã đăng nhập → YouTube nhận ra tài khoản Premium,
    trả thêm format 774 (Opus 256k) và 141 (AAC 256k). Client web_music là client trả các format này."""
    browser = cookie_browser()
    if not browser:
        return {}
    return {
        "cookiesfrombrowser": (browser,),
        "extractor_args": {"youtube": {"player_client": ["default", "web_music"]}},
    }


def installed_browsers() -> list[str]:
    if sys.platform != "darwin":
        return list(BROWSERS)
    apps = {p.stem for d in (Path("/Applications"), Path.home() / "Applications") if d.exists() for p in d.glob("*.app")}
    return [b for b, app in BROWSERS.items() if app in apps] or list(BROWSERS)


def setup_cookies() -> None:
    current = cookie_browser()
    console.print(Panel(
        "Tool sẽ đọc cookie YouTube từ trình duyệt bạn đang đăng nhập tài khoản [bold]YouTube Music Premium[/].\n"
        "Cookie chỉ dùng trên máy này, không gửi đi đâu ngoài YouTube.\n"
        "[dim]Chrome/Brave/Edge: macOS sẽ hỏi quyền Keychain lần đầu → bấm \"Always Allow\".\n"
        "Safari: cần cấp Full Disk Access cho app Terminal (System Settings → Privacy & Security).[/]",
        title="Đăng nhập Premium", border_style="magenta"))
    browsers = installed_browsers()
    for i, b in enumerate(browsers, 1):
        console.print(f"  [cyan]{i}[/]) {b}" + ("  [green](đang dùng)[/]" if b == current else ""))
    console.print("  [cyan]0[/]) Tắt — không dùng cookie")
    c = ask_choice("Chọn trình duyệt", [str(i) for i in range(len(browsers) + 1)], "1")
    cfg = load_config()
    if c == "0":
        cfg.pop("cookies_browser", None)
        save_config(cfg)
        console.print("Đã tắt cookie.")
        return
    cfg["cookies_browser"] = browsers[int(c) - 1]
    save_config(cfg)
    verify_premium()


def verify_premium() -> bool | None:
    """Thử lấy format của 1 bài nhạc để xem tài khoản có được nhận là Premium không."""
    with console.status(f"Đang kiểm tra cookie từ {cookie_browser()}..."):
        try:
            info = fetch_info("https://music.youtube.com/watch?v=dQw4w9WgXcQ", playlist=False)
        except Exception as e:  # noqa: BLE001 — lỗi đọc cookie có nhiều loại
            console.print(f"[red]Không đọc được cookie:[/] {escape(str(e))}")
            return None
    ids = {f.get("format_id") for f in info.get("formats") or []}
    premium = sorted(ids & PREMIUM_AUDIO.keys())
    if premium:
        console.print("[green]✔ Đã nhận Premium.[/] Có thêm: " + ", ".join(f"{i} {PREMIUM_AUDIO[i]}" for i in premium))
        return True
    console.print("[yellow]⚠ Đọc được cookie nhưng không thấy format Premium.[/] "
                  "Kiểm tra trình duyệt đó đã đăng nhập đúng tài khoản Premium trên youtube.com chưa.")
    return False


def base_opts() -> dict:
    return cookie_opts() | {
        "js_runtimes": js_runtimes(),
        "paths": {"home": str(DOWNLOAD_DIR)},
        "outtmpl": OUTTMPL,
        "noprogress": False,
        "quiet": False,
        "no_warnings": False,
    }


def human_size(n: float | None) -> str:
    if not n:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def human_duration(sec: float | None) -> str:
    if not sec:
        return "?"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fsize(f: dict, duration: float | None = None) -> float | None:
    size = f.get("filesize") or f.get("filesize_approx")
    if not size and duration and f.get("tbr"):
        size = f["tbr"] * 1000 / 8 * duration  # ước lượng từ bitrate
    return size


def fetch_info(url: str, playlist: bool) -> dict:
    opts = cookie_opts() | {
        "js_runtimes": js_runtimes(),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": not playlist,
        "extract_flat": "in_playlist" if playlist else False,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def run_download(url: str, extra: dict, playlist: bool) -> list[Path]:
    """Tải, trả về danh sách file cuối cùng (sau convert)."""
    files: list[Path] = []
    opts = base_opts() | {"noplaylist": not playlist}
    if playlist:
        opts["outtmpl"] = PLAYLIST_OUTTMPL
    opts |= extra
    opts["post_hooks"] = [lambda fn: files.append(Path(fn))]
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            code = ydl.download([url])
    except yt_dlp.utils.DownloadError as e:
        console.print(f"[red]Lỗi tải:[/] {escape(str(e))}")
        return files
    except KeyboardInterrupt:
        console.print("\n[yellow]Đã huỷ tải.[/]")
        return files
    if code == 0:
        console.print(f"[green]✔ Xong.[/] File nằm trong: [bold]{DOWNLOAD_DIR}[/]")
    else:
        console.print("[yellow]Tải xong nhưng có lỗi với một số mục.[/]")
    return files


def download_audio(url: str, extra: dict, playlist: bool) -> None:
    files = [f for f in run_download(url, extra, playlist) if f.exists()]
    if files and Prompt.ask("Kiểm tra chất lượng file vừa tải?", choices=["y", "n"], default="n") == "y":
        check_files(files)


def ask_choice(prompt: str, valid: list[str], default: str | None = None) -> str:
    return Prompt.ask(prompt, choices=valid, default=default, show_choices=False)


# ---------------------------------------------------------------- video options

def resolutions(info: dict) -> list[tuple[int, int | None, float | None]]:
    """Trả về [(height, fps, ước lượng dung lượng video+audio)] giảm dần."""
    formats = info.get("formats") or []
    best_audio = max(
        (f for f in formats if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")),
        key=lambda f: f.get("abr") or 0,
        default=None,
    )
    dur = info.get("duration")
    audio_size = fsize(best_audio, dur) if best_audio else 0
    by_height: dict[int, dict] = {}
    for f in formats:
        h = f.get("height")
        if not h or f.get("vcodec") in (None, "none"):
            continue
        cur = by_height.get(h)
        if cur is None or (f.get("tbr") or 0) > (cur.get("tbr") or 0):
            by_height[h] = f
    out = []
    for h in sorted(by_height, reverse=True):
        f = by_height[h]
        size = fsize(f, dur)
        if size and f.get("acodec") in (None, "none"):
            size += audio_size or 0
        out.append((h, f.get("fps"), size))
    return out


def pick_resolution(info: dict) -> dict | None:
    res = resolutions(info)
    if not res:
        console.print("[yellow]Không đọc được danh sách độ phân giải.[/]")
        return None
    t = Table(title="Độ phân giải có sẵn", header_style="bold cyan")
    t.add_column("#", justify="right")
    t.add_column("Chất lượng")
    t.add_column("FPS", justify="right")
    t.add_column("Ước lượng", justify="right")
    for i, (h, fps, size) in enumerate(res, 1):
        t.add_row(str(i), f"{h}p", str(int(fps)) if fps else "-", human_size(size))
    console.print(t)
    idx = ask_choice("Chọn số", [str(i) for i in range(1, len(res) + 1)], "1")
    h = res[int(idx) - 1][0]
    return video_opts(h)


def video_opts(max_height: int | None = None) -> dict:
    sort = [f"res:{max_height}"] if max_height else []
    return {
        "format": "bv*+ba/b",
        "format_sort": sort + ["ext:mp4:m4a"],
        "merge_output_format": "mp4",
    }


def audio_opts(codec: str, quality: str | None = None) -> dict:
    pp = {"key": "FFmpegExtractAudio", "preferredcodec": codec}
    if quality:
        pp["preferredquality"] = quality
    return {
        # m4a/opus: chọn đúng luồng gốc để chỉ tách ra, không encode lại
        # 774/141 là format Premium (chỉ có khi dùng cookie tài khoản Premium)
        "format": {"m4a": "141/ba[ext=m4a]/ba/b", "opus": "774/ba[acodec=opus]/ba/b"}.get(codec, "774/141/ba/b"),
        "postprocessors": [pp, {"key": "FFmpegMetadata"}, {"key": "EmbedThumbnail"}],
        "writethumbnail": True,
    }


def pick_mp3() -> dict:
    console.print("  [cyan]1[/]) 320 kbps   [cyan]2[/]) 192 kbps   [cyan]3[/]) 128 kbps")
    q = {"1": "320", "2": "192", "3": "128"}[ask_choice("Bitrate", ["1", "2", "3"], "2")]
    return audio_opts("mp3", q)


def pick_format_manual(info: dict) -> dict | None:
    formats = [f for f in info.get("formats") or [] if f.get("format_id") and f.get("ext") != "mhtml"]
    if not formats:
        return None
    t = Table(title="Tất cả format", header_style="bold cyan")
    for col in ("ID", "Ext", "Độ phân giải", "FPS", "Video codec", "Audio codec", "Bitrate", "Dung lượng"):
        t.add_column(col)
    for f in formats:
        vc = f.get("vcodec") or "?"
        ac = f.get("acodec") or "?"
        t.add_row(
            f["format_id"],
            f.get("ext") or "?",
            "audio only" if vc == "none" else (f.get("resolution") or "?"),
            str(int(f["fps"])) if f.get("fps") else "",
            "" if vc == "none" else vc.split(".")[0],
            "" if ac == "none" else ac.split(".")[0],
            f"{int(f['tbr'])}k" if f.get("tbr") else "",
            human_size(fsize(f, info.get("duration"))),
        )
    console.print(t)
    console.print("[dim]Nhập 1 ID, hoặc ghép video+audio dạng [bold]137+140[/]. Enter để quay lại.[/]")
    ids = {f["format_id"] for f in formats}
    while True:
        sel = Prompt.ask("Format", default="").strip()
        if not sel:
            return None
        parts = sel.split("+")
        if all(p in ids for p in parts):
            opts = {"format": sel}
            if len(parts) > 1:
                opts["merge_output_format"] = "mp4"
            return opts
        console.print("[red]ID không hợp lệ.[/]")


def pick_subtitles(info: dict) -> dict | None:
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    langs: list[tuple[str, bool]] = [(k, False) for k in manual if k != "live_chat"]
    # phụ đề tự động: chỉ đưa vài ngôn ngữ phổ biến để danh sách không quá dài
    for k in ("vi", "en", "ja", "ko", "zh-Hans", "zh-Hant", "fr", "es", "de"):
        if k in auto and k not in manual:
            langs.append((k, True))
    if not langs:
        console.print("[yellow]Video không có phụ đề.[/]")
        return None
    t = Table(title="Phụ đề", header_style="bold cyan")
    t.add_column("#", justify="right")
    t.add_column("Ngôn ngữ")
    t.add_column("Loại")
    for i, (k, is_auto) in enumerate(langs, 1):
        name = ((manual.get(k) or auto.get(k) or [{}])[0]).get("name") or ""
        t.add_row(str(i), escape(f"{k}  {name}"), "tự động" if is_auto else "gốc")
    console.print(t)
    idx = ask_choice("Chọn số", [str(i) for i in range(1, len(langs) + 1)], "1")
    lang, is_auto = langs[int(idx) - 1]
    return {
        "skip_download": True,
        "writesubtitles": not is_auto,
        "writeautomaticsub": is_auto,
        "subtitleslangs": [lang],
        "subtitlesformat": "vtt/best",
        "postprocessors": [{"key": "FFmpegSubtitlesConvertor", "format": "srt", "when": "before_dl"}],
    }


THUMB_OPTS = {
    "skip_download": True,
    "writethumbnail": True,
    "postprocessors": [{"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"}],
}


# ---------------------------------------------------------------- kiểm tra chất lượng

LEVEL_STYLE = {"ok": ("green", "✔"), "info": ("cyan", "ℹ"), "warn": ("yellow", "⚠"), "bad": ("red", "✘")}
SPEC_LEFT, SPEC_RIGHT, SPEC_LINES = 7, 23, 22  # mỗi dòng terminal = 2 hàng pixel (ký tự ▀)
colormap = analyze.colormap


def spectro_cols() -> int:
    return max(30, min(220, console.width - SPEC_LEFT - SPEC_RIGHT))


def render_spectrogram(r: analyze.Report) -> Text:
    spec = r.spectro
    px, cols = spec.shape
    nyq = r.spectro_fmax or r.sample_rate / 2
    rgb = colormap((spec - analyze.SPEC_FLOOR_DB) / -analyze.SPEC_FLOOR_DB)
    row_db = spec.mean(axis=1)
    out = Text()
    for li in range(px // 2):
        top, bot = px - 1 - 2 * li, px - 2 - 2 * li
        f_hi, f_lo = nyq * (top + 1) / px, nyq * bot / px
        out.append(f"{f_hi / 1000:5.1f}k " if li % 2 == 0 else " " * SPEC_LEFT, style="dim")
        for c in range(cols):
            out.append("▀", Style(color=Color.from_rgb(*rgb[top, c]), bgcolor=Color.from_rgb(*rgb[bot, c])))
        out.append(f" {(row_db[top] + row_db[bot]) / 2:5.0f} dB", style="dim")
        if r.cutoff_hz is not None and f_lo <= r.cutoff_hz < f_hi:
            out.append(f" ◀ cắt {r.cutoff_hz / 1000:.1f}k", style="bold red")
        out.append("\n")
    # trục thời gian
    axis = [" "] * cols
    for frac in (0, 0.25, 0.5, 0.75, 1):
        label = human_duration(r.analyzed_seconds * frac) if frac else "0:00"
        pos = min(int(frac * (cols - 1)), cols - len(label))
        axis[pos: pos + len(label)] = label
    out.append(" " * SPEC_LEFT + "".join(axis) + "\n", style="dim")
    # chú thích màu
    out.append(" " * SPEC_LEFT + f"{analyze.SPEC_FLOOR_DB} dB ", style="dim")
    for c in colormap(np.linspace(0, 1, 30)):
        out.append("█", Style(color=Color.from_rgb(*c)))
    out.append(" 0 dB  (so với chỗ to nhất)", style="dim")
    return out


def fmt_format(r: analyze.Report) -> str:
    parts = [r.codec.upper(), f"{r.sample_rate / 1000:g} kHz"]
    if r.bits:
        parts.append(f"{r.bits}-bit")
    if r.bitrate:
        parts.append(f"{r.bitrate // 1000} kbps")
    parts.append({1: "mono", 2: "stereo"}.get(r.channels, f"{r.channels} kênh"))
    return " · ".join(parts)


def rate(value: float | None, fmt: str, bands: list[tuple[float, str, str]]) -> str:
    """Tô màu giá trị theo ngưỡng: bands = [(ngưỡng_dưới, màu, nhận xét), ...] giảm dần."""
    if value is None or value == float("-inf"):
        return "[dim]?[/]"
    for threshold, color, label in bands:
        if value >= threshold:
            return f"[{color}]{fmt.format(value)}[/] [dim]{label}[/]"
    return fmt.format(value)


def fmt_date(d: str | None) -> str | None:
    if d and len(d) == 8 and d.isdigit():  # 20091025 → 2009-10-25
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return d


def info_table(r: analyze.Report) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style="bold cyan", no_wrap=True)
    t.add_column()
    tag = r.tags.get
    rows = [
        ("Bài hát", escape(tag("title") or "")),
        ("Nghệ sĩ", escape(tag("artist") or tag("album_artist") or "")),
        ("Album", escape(tag("album") or "")),
        ("Phát hành", fmt_date(tag("date") or tag("year") or tag("originaldate"))),
        ("Thể loại", escape(tag("genre") or "")),
        ("Track", "/".join(filter(None, [tag("track")])) + (f"  (disc {tag('disc')})" if tag("disc") else "")),
        ("Hãng / ISRC", " · ".join(filter(None, [tag("label") or tag("publisher") or tag("organization"),
                                                  tag("isrc") or tag("tsrc")]))),
        ("File", f"{escape(r.path.name)}  [dim]{human_size(r.file_size)}[/]"),
        ("Container", r.container),
        ("Codec", r.codec_long + (f" [dim]({r.profile})[/]" if r.profile and r.profile != "unknown" else "")),
        ("Thông số", fmt_format(r) + f"  ·  {human_duration(r.duration)}"),
    ]
    if r.lossless_container and r.bits and r.bitrate:
        pcm = r.sample_rate * r.bits * r.channels
        rows.append(("Tỉ lệ nén", f"{r.bitrate / pcm * 100:.0f}% so với PCM gốc"))
    enc = r.encoder or ""
    if r.lame:
        lame = " · ".join(filter(None, [r.lame.get("version"), r.lame.get("kind"),
                                         f"lowpass {r.lame['lowpass'] / 1000:g} kHz" if r.lame.get("lowpass") else None]))
        enc = lame if not enc or enc.strip(". ") in lame else f"{enc}  [dim]header:[/] {lame}"
    rows.append(("Encoder", enc))
    rows.append(("Ảnh bìa", r.cover or "[dim]không có[/]"))
    rg = tag("replaygain_track_gain")
    if rg:
        rows.append(("ReplayGain", f"track {rg}" + (f" · album {tag('replaygain_album_gain')}"
                                                   if tag("replaygain_album_gain") else "")))
    for k, v in rows:
        if v:
            t.add_row(k, str(v))
    return t


def measure_table(r: analyze.Report) -> Table:
    t = Table.grid(padding=(0, 2))
    t.add_column(style="bold cyan", no_wrap=True)
    t.add_column()
    nyq = r.sample_rate / 2
    t.add_row("Băng thông",
              f"[red]đến {r.cutoff_hz / 1000:.1f} kHz[/] [dim](vách cắt {r.cliff_db:.0f} dB, Nyquist {nyq / 1000:g} kHz)[/]"
              if r.cutoff_hz else f"[green]đầy đủ đến ~{nyq / 1000:g} kHz[/] [dim](không có vách cắt)[/]")
    t.add_row("Loudness", "  ·  ".join([
        rate(r.lufs, "{:.1f} LUFS", [(-9, "red", "rất to"), (-12, "yellow", "to"), (-18, "green", "vừa"),
                                     (-99, "cyan", "nhỏ")]),
        "LRA " + rate(r.lra, "{:.1f} LU", [(10, "green", "biến thiên nhiều"), (5, "green", ""), (0, "yellow", "rất phẳng")]),
        "True peak " + rate(r.true_peak, "{:+.1f} dBTP", [(0, "red", "vượt 0"), (-1, "yellow", "sát trần"),
                                                         (-99, "green", "")]),
    ]))
    t.add_row("Dải động", "  ·  ".join([
        rate(round(r.dr) if r.dr is not None else None, "DR{:.0f}", [(14, "green", "rất tốt"), (11, "green", "tốt"), (8, "yellow", "trung bình"),
                                (0, "red", "bị nén mạnh")]),
        f"Peak {r.peak_db:.1f} dBFS",
        rate(r.clip_pct, "clipping {:.2f}%", [(0.01, "red", ""), (0, "green", "")]),
    ]))
    if r.stereo:
        extra = []
        if r.stereo_corr is not None and "giả" not in r.stereo:
            extra.append(f"tương quan L/R {r.stereo_corr:.2f}")
        if r.side_db is not None:
            extra.append(f"side/mid {r.side_db:.0f} dB")
        t.add_row("Stereo", r.stereo + (f"  [dim]({', '.join(extra)})[/]" if extra else ""))
    if r.dc_db is not None:
        t.add_row("DC offset", rate(r.dc_db, "{:.0f} dBFS", [(-40, "red", "cao"), (-999, "green", "")]))
    if r.fake_24bit is not None:
        if r.fake_24bit:
            depth = "[yellow]24-bit giả (thực chất 16-bit)[/]"
        elif r.cutoff_hz is not None:
            depth = "24-bit [dim](nguồn đã qua lossy nên 24-bit không có ý nghĩa)[/]"
        else:
            depth = "[green]24-bit thật[/] [dim](có dữ liệu ở 8 bit thấp)[/]"
        t.add_row("Bit depth", depth)
    return t


def render_report(r: analyze.Report) -> None:
    color, icon = LEVEL_STYLE[r.level]
    if r.error:
        console.print(f"[{color}]{icon} {escape(r.path.name)}: {r.verdict}[/]")
        return
    console.print(Panel(info_table(r), title="Thông tin bài nhạc", title_align="left", border_style="cyan"))
    console.print(Panel(measure_table(r), title="Đo đạc", title_align="left", border_style="cyan"))
    if r.spectro is not None:
        console.rule("[bold]Phổ tần số theo thời gian[/] [dim](trục dọc: tần số, trục ngang: thời gian)[/]")
        console.print(render_spectrogram(r), soft_wrap=True, crop=False)
    verdict = Text.from_markup(f"[bold {color}]{icon} {r.verdict}[/]")
    for n in r.notes:
        verdict.append(f"\n  • {n}")
    console.print(Panel(verdict, title="Kết luận", title_align="left", border_style=color))


def check_files(files: list[Path]) -> None:
    files = [f for f in files if f.suffix.lower() in analyze.AUDIO_EXTS]
    if not files:
        console.print("[yellow]Không có file audio nào để kiểm tra.[/]")
        return
    if len(files) == 1:
        with console.status(f"Đang phân tích: {escape(files[0].name)}"):
            r = analyze.analyze(files[0], spectro_cols=spectro_cols(), spectro_rows=SPEC_LINES * 2)
        render_report(r)
        if r.cutoff_hz and r.cutoff_hz < 21000 and not r.tags.get("ytd_upscaled") and Prompt.ask(
                "Thử upscale dải cao (FlashSR)?", choices=["y", "n"], default="n") == "y":
            enhance_file(files[0], r)
        return
    reports = []
    for i, f in enumerate(files, 1):
        with console.status(f"Đang phân tích ({i}/{len(files)}): {escape(f.name)}"):
            reports.append(analyze.analyze(f))
    t = Table(title=f"Kiểm tra {len(reports)} file", header_style="bold cyan")
    for col in ("File", "Định dạng", "Cắt tần", "LUFS", "DR", "Kết luận"):
        t.add_column(col, overflow="fold")
    for r in reports:
        color, icon = LEVEL_STYLE[r.level]
        t.add_row(
            escape(r.path.name),
            "" if r.error else fmt_format(r),
            "-" if r.error else (f"{r.cutoff_hz / 1000:.1f} kHz" if r.cutoff_hz else "không"),
            f"{r.lufs:.1f}" if r.lufs not in (None, float("-inf")) else "?",
            f"{r.dr:.0f}" if r.dr is not None else "?",
            f"[{color}]{icon} {r.verdict}[/]" + "".join(
                f"\n[dim]• {n}[/]" for n in r.notes if any(k in n for k in ("24-bit", "clipping", "True peak", "Stereo"))),
        )
    console.print(t)
    bad = sum(r.level == "bad" for r in reports)
    console.print(f"[bold]Tổng:[/] {len(reports)} file, [red]{bad} đáng ngờ[/]. "
                  "Kiểm tra từng file để xem phổ và thông tin chi tiết.")


# ---------------------------------------------------------------- upscale dải cao

def enhance_file(path: Path, r: analyze.Report | None = None) -> None:
    if r is None:
        with console.status(f"Đang đo vách cắt: {escape(path.name)}"):
            r = analyze.analyze(path)
    if r.error:
        console.print(f"[red]Không đọc được file:[/] {r.error}")
        return
    if r.tags.get("ytd_upscaled"):
        console.print("[yellow]File này đã là bản Upscale rồi.[/]")
        return
    if not r.cutoff_hz or r.cutoff_hz >= 21000:
        console.print("[green]Không thấy vách cắt dưới 21 kHz — không cần upscale.[/]")
        return
    missing = enhance.missing_parts()
    if missing:
        console.print(Panel(
            "Lần đầu cần tải về (lưu ở ~/.local/share/ytd, tổng ~4.3 GB):\n"
            + "\n".join(f"  • {m}" for m in missing)
            + f"\n[dim]Ổ đĩa còn trống: {human_size(shutil.disk_usage(Path.home()).free)}. "
              "Model FlashSR giấy phép phi thương mại — chỉ dùng cá nhân.[/]",
            title="Cài FlashSR", border_style="magenta"))
        if Prompt.ask("Tải và cài?", choices=["y", "n"], default="y") == "n":
            return
        try:
            enhance.install(lambda m: console.print(f"[cyan]→[/] {m}"))
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]Cài thất bại:[/] {escape(str(e))}")
            return
    console.print(Panel(
        f"Giữ nguyên 100% âm thanh gốc dưới [bold]{r.cutoff_hz / 1000:.1f} kHz[/], "
        "FlashSR tái tạo phần phía trên.\n"
        "[yellow]Phần tái tạo là âm thanh mới, không phải âm thanh gốc được khôi phục.[/]\n"
        f"[dim]Kết quả: FLAC 24-bit/48 kHz, có tag {enhance.TAG} để không bị nhầm là lossless thật.[/]",
        title="Upscale dải cao", border_style="magenta"))
    from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn, TimeRemainingColumn
    t0 = time.time()
    with Progress(TextColumn("[magenta]FlashSR"), BarColumn(), TextColumn("{task.completed}/{task.total} đoạn"),
                  TimeElapsedColumn(), TextColumn("còn"), TimeRemainingColumn(), console=console) as prog:
        task = prog.add_task("sr", total=None)
        try:
            dst = enhance.enhance(path, r.cutoff_hz,
                                  progress=lambda i, n: prog.update(task, completed=i, total=n),
                                  log=lambda m: prog.console.print(f"[dim]{m}[/]"))
        except KeyboardInterrupt:
            console.print("[yellow]Đã huỷ.[/]")
            return
        except Exception as e:  # noqa: BLE001
            console.print(f"[red]Lỗi khi chạy FlashSR:[/] {escape(str(e))}")
            return
    console.print(f"[green]✔ Xong sau {human_duration(time.time() - t0)}:[/] {escape(str(dst))}")
    compare_files(path, dst)


# ---------------------------------------------------------------- so sánh 2 bản

A_RGB, B_RGB, AB_RGB = (0, 175, 255), (255, 60, 200), (150, 150, 150)  # chỉ A · chỉ B · cả hai


def freq_axis(cols: int, fmax: float, marks: list[tuple[float, str]]) -> Text:
    """Trục tần số tuyến tính 0 → fmax, kèm dấu ▲ tại các tần số trong marks [(Hz, màu)]."""
    step = next(st for st in (1000, 2000, 4000, 5000, 10000, 20000) if fmax / st <= cols / 7)
    styles = {min(int(f / fmax * (cols - 1)), cols - 1): color for f, color in marks}
    axis = [" "] * cols
    for f in np.arange(0, fmax + 1, step):
        label = f"{f / 1000:g}k"
        pos = min(int(f / fmax * (cols - 1)), cols - len(label))
        span = range(max(0, pos - 1), pos + len(label) + 1)
        if all(c == " " for c in axis[span.start: span.stop]) and not any(i in styles for i in span):
            axis[pos: pos + len(label)] = label
    out = Text(" " * SPEC_LEFT)
    for i, ch in enumerate(axis):
        if i in styles:
            out.append("▲", style=f"bold {styles[i]}")
        else:
            out.append(ch, style="dim")
    return out


def render_overlay(ra: analyze.Report, rb: analyze.Report, fmax: float, cols: int, lines: int = 12) -> Text:
    """Phổ trung bình của 2 bản chồng lên nhau: xám = cả hai cùng có, xanh = chỉ A, hồng = chỉ B."""
    def levels(r: analyze.Report) -> np.ndarray:
        freqs, db = r.spectrum
        idx = (freqs / fmax * cols).astype(int)
        out = np.full(cols, -np.inf)
        ok = idx < cols
        np.maximum.at(out, idx[ok], db[ok])
        return out

    la, lb = levels(ra), levels(rb)
    top = max(la.max(), lb.max())
    span = 100.0
    px = lines * 2
    thresh = top - span + (np.arange(px) + 0.5) * span / px  # hàng pixel 0 = dưới cùng
    fill_a, fill_b = la[None, :] >= thresh[:, None], lb[None, :] >= thresh[:, None]
    out = Text()
    for li in range(lines):
        r_top, r_bot = px - 1 - 2 * li, px - 2 - 2 * li
        label = {0: "0 dB", lines // 2: f"-{span / 2:.0f}", lines - 1: f"-{span:.0f}"}.get(li, "")
        out.append(f"{label:>{SPEC_LEFT - 1}} ", style="dim")
        for c in range(cols):
            def color(rr: int) -> Color | None:
                a, b = fill_a[rr, c], fill_b[rr, c]
                rgb = AB_RGB if a and b else A_RGB if a else B_RGB if b else None
                return Color.from_rgb(*rgb) if rgb else None
            fg, bg = color(r_top), color(r_bot)
            if fg is None and bg is None:
                out.append(" ")
            elif fg is None:
                out.append("▄", Style(color=bg))
            else:
                out.append("▀", Style(color=fg, bgcolor=bg))
        out.append("\n")
    marks = [(r.cutoff_hz, c) for r, c in ((ra, "#00afff"), (rb, "#ff3cc8")) if r.cutoff_hz]
    out.append_text(freq_axis(cols, fmax, marks))
    out.append("\n" + " " * SPEC_LEFT)
    out.append("█ cả hai cùng có  ", Style(color=Color.from_rgb(*AB_RGB)))
    out.append("█ chỉ A  ", Style(color=Color.from_rgb(*A_RGB)))
    out.append("█ chỉ B", Style(color=Color.from_rgb(*B_RGB)))
    out.append("   ▲ vách cắt", style="dim")
    return out


def bandwidth(r: analyze.Report) -> str:
    if r.cutoff_hz:
        return f"[red]đến {r.cutoff_hz / 1000:.1f} kHz[/]"
    return f"[green]đầy đủ ~{r.sample_rate / 2000:g} kHz[/]"


def compare_table(ra: analyze.Report, rb: analyze.Report) -> Table:
    t = Table(header_style="bold", expand=True)
    t.add_column("", style="bold cyan", no_wrap=True)
    t.add_column("A", style="", ratio=1, overflow="fold", header_style="bold #00afff")
    t.add_column("B", style="", ratio=1, overflow="fold", header_style="bold #ff3cc8")

    def num(v: float | None, fmt: str) -> str:
        return "?" if v is None or v == float("-inf") else fmt.format(v)

    for label, f in (
        ("File", lambda r: escape(r.path.name)),
        ("Định dạng", fmt_format),
        ("Dung lượng", lambda r: f"{human_size(r.file_size)} · {human_duration(r.duration)}"),
        ("Băng thông", bandwidth),
        ("Loudness", lambda r: f"{num(r.lufs, '{:.1f}')} LUFS · LRA {num(r.lra, '{:.1f}')}"),
        ("True peak", lambda r: f"{num(r.true_peak, '{:.1f}')} dBTP"),
        ("Dải động", lambda r: f"DR{num(r.dr, '{:.0f}')}"),
        ("Kết luận", lambda r: f"[{LEVEL_STYLE[r.level][0]}]{LEVEL_STYLE[r.level][1]} {r.verdict}[/]"),
    ):
        t.add_row(label, f(ra), f(rb))
    return t


def compare_files(a: Path, b: Path, ask_play: bool = True) -> None:
    from ytd import compare
    # bản Upscale luôn để bên B cho dễ đọc
    if enhance.is_upscaled_name(a.stem) and not enhance.is_upscaled_name(b.stem):
        a, b = b, a
    fmax = max(analyze.sample_rate(a), analyze.sample_rate(b)) / 2
    lines = max(10, min(16, (console.height - 20) // 2))
    reports = []
    for i, p in enumerate((a, b)):
        with console.status(f"Đang phân tích {'AB'[i]}: {escape(p.name)}"):
            reports.append(analyze.analyze(p, spectro_cols=spectro_cols(), spectro_rows=lines * 2,
                                           spectro_fmax=fmax))
    ra, rb = reports
    for r in reports:
        if r.error:
            console.print(f"[red]Không đọc được {escape(r.path.name)}:[/] {escape(str(r.error))}")
            return
    cuts = [r.cutoff_hz or r.sample_rate / 2 for r in reports]
    band = min(cuts) - 1500  # dưới vách cắt thấp hơn (trừ vùng chuyển tiếp) — dải cả hai cùng có
    with console.status("Đang căn thời gian và null test..."):
        xa, xb = compare.load(a), compare.load(b)
        m = compare.match(xa, xb, band)
        del xa, xb

    console.print(Panel(compare_table(ra, rb), title="So sánh 2 bản", title_align="left", border_style="cyan"))
    console.rule("[bold]Phổ trung bình[/] [dim](trục ngang: tần số · cao hơn = mạnh hơn)[/]")
    console.print(render_overlay(ra, rb, fmax, spectro_cols()), soft_wrap=True, crop=False)
    for label, r, color in (("A", ra, "#00afff"), ("B", rb, "#ff3cc8")):
        console.rule(f"[bold {color}]{label}[/] [dim]{escape(r.path.name)}[/]")
        console.print(render_spectrogram(r), soft_wrap=True, crop=False)

    notes = Text()
    ca, cb = ra.cutoff_hz or ra.sample_rate / 2, rb.cutoff_hz or rb.sample_rate / 2
    if abs(ca - cb) < 500:
        notes.append(f"• Băng thông như nhau (~{ca / 1000:.1f} kHz)\n")
    else:
        hi, lo, hi_r = ("B", "A", rb) if cb > ca else ("A", "B", ra)
        src = " — phần thêm này là âm tái tạo (Upscale)" if hi_r.tags.get("ytd_upscaled") else ""
        notes.append(f"• {hi} có thêm dải {min(ca, cb) / 1000:.1f} → {max(ca, cb) / 1000:.1f} kHz mà {lo} không có{src}\n")
    if ra.lufs not in (None, float("-inf")) and rb.lufs not in (None, float("-inf")):
        d = rb.lufs - ra.lufs
        louder = "như nhau" if abs(d) < 0.3 else f"B {'to' if d > 0 else 'nhỏ'} hơn {abs(d):.1f} LU"
        notes.append(f"• Độ to: {louder}\n")
    if m.residual_db is None:
        notes.append("• Null test: không căn được thời gian — có thể là 2 bản khác nhau (khác bản phối / khác bài)",
                     style="yellow")
    else:
        level, desc = compare.describe_residual(m.residual_db)
        color, icon = LEVEL_STYLE[level]
        shift = f", B lệch {m.lag / compare.SR * 1000:+.1f} ms" if m.lag else ""
        notes.append(f"• Null test dưới {m.band_hz / 1000:.1f} kHz: ")
        notes.append(f"{icon} {desc}", style=f"bold {color}")
        notes.append(f" (phần khác nhau {m.residual_db:.0f} dB so với tín hiệu{shift})", style="dim")
    console.print(Panel(notes, title="Kết luận", title_align="left", border_style="cyan"))
    if ask_play and sys.stdin.isatty() and Prompt.ask(
            "Nghe so sánh A/B (Tab để chuyển bản)?", choices=["y", "n"], default="y") == "y":
        play_files([a, b])


def play_files(paths: list[Path], band: tuple[float, float] | None = None, shift: bool = False) -> None:
    from ytd import player
    tracks, ref = [], None
    for p in paths:
        with console.status(f"Đang nạp {escape(p.name)}..."):
            try:
                t, lag = player.load_track(p, ref)
            except Exception as e:  # noqa: BLE001 — file hỏng / ffmpeg lỗi
                console.print(f"[red]Không nạp được {escape(p.name)}:[/] {escape(str(e))}")
                return
        if ref is not None and lag:
            console.print(f"[dim]{escape(p.name)}: lệch {lag / player.SR * 1000:+.1f} ms so với bản đầu — đã căn lại[/]")
        ref = t.audio if ref is None else ref
        tracks.append(t)
    player.run(tracks, band, shift)


def parse_path(text: str) -> Path | None:
    """Nhận đường dẫn gõ tay hoặc kéo-thả vào terminal (có thể có dấu nháy / \\ escape)."""
    text = text.strip()
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = [text]
    cand = Path(" ".join(parts) if len(parts) > 1 else (parts[0] if parts else "")).expanduser()
    return cand if text and cand.exists() else None


# ---------------------------------------------------------------- menus

def show_video(info: dict) -> None:
    views = info.get("view_count")
    body = (
        f"[bold]{escape(info.get('title') or '?')}[/]\n"
        f"Kênh: {escape(info.get('channel') or info.get('uploader') or '?')}   "
        f"Thời lượng: {human_duration(info.get('duration'))}"
        + (f"   Lượt xem: {views:,}" if isinstance(views, int) else "")
    )
    audio = best_audio_label(info)
    if audio:
        body += f"\nAudio tốt nhất: {audio}"
    console.print(Panel(body, border_style="cyan"))


def best_audio_label(info: dict) -> str | None:
    formats = {f.get("format_id"): f for f in info.get("formats") or []}
    for fid in ("774", "141"):
        if fid in formats:
            return f"[magenta]{PREMIUM_AUDIO[fid]}[/] [dim](format {fid})[/]"
    for fid, name in (("251", "Opus ~130k"), ("140", "AAC 128k")):
        if fid in formats:
            hint = "" if cookie_browser() else "  [dim]— có Premium? gõ [bold]cookies[/] ở màn hình chính[/]"
            return f"{name} [dim](format {fid})[/]{hint}"
    return None


def video_menu(url: str, info: dict) -> None:
    show_video(info)
    best_h = max((h for h, _, _ in resolutions(info)), default=None)
    options = [
        ("1", f"Video chất lượng cao nhất (MP4{f', {best_h}p' if best_h else ''})"),
        ("2", "Chọn độ phân giải video"),
        ("3", "Chỉ audio — MP3"),
        ("4", "Chỉ audio — M4A (giữ nguyên, không convert" + (", Premium 256k nếu có)" if cookie_browser() else ")")),
        ("5", "Chỉ audio — Opus (chất lượng gốc tốt nhất, không convert"
              + (", Premium 256k nếu có)" if cookie_browser() else ")")),
        ("6", "Chỉ audio — FLAC (convert từ Opus, file to, chất lượng = Opus)"),
        ("7", "Chọn format thủ công (xem toàn bộ format)"),
        ("8", "Tải phụ đề (.srt)"),
        ("9", "Tải thumbnail (.jpg)"),
        ("0", "Quay lại / nhập link khác"),
    ]
    while True:
        for k, label in options:
            console.print(f"  [cyan]{k}[/]) {label}")
        c = ask_choice("Lựa chọn", [k for k, _ in options], "1")
        extra = None
        if c == "0":
            return
        if c == "1":
            extra = video_opts()
        elif c == "2":
            extra = pick_resolution(info)
        elif c == "3":
            extra = pick_mp3()
        elif c == "4":
            extra = audio_opts("m4a")
        elif c == "5":
            extra = audio_opts("opus")
        elif c == "6":
            extra = audio_opts("flac")
        elif c == "7":
            extra = pick_format_manual(info)
        elif c == "8":
            extra = pick_subtitles(info)
        elif c == "9":
            extra = THUMB_OPTS
        if extra:
            target = info.get("webpage_url") or url
            if c in ("3", "4", "5", "6"):
                download_audio(target, extra, playlist=False)
            else:
                run_download(target, extra, playlist=False)
            if Prompt.ask("Tải thêm option khác cho video này?", choices=["y", "n"], default="n") == "n":
                return


def playlist_menu(url: str, info: dict) -> None:
    entries = list(info.get("entries") or [])
    console.print(Panel(
        f"[bold]Playlist:[/] {escape(info.get('title') or '?')}\n"
        f"Kênh: {escape(info.get('channel') or info.get('uploader') or '?')}   Số video: {len(entries)}",
        border_style="magenta",
    ))
    for i, e in enumerate(entries[:15], 1):
        console.print(f"  [dim]{i:>3}.[/] {escape(e.get('title') or e.get('id') or '')}  [dim]{human_duration(e.get('duration'))}[/]")
    if len(entries) > 15:
        console.print(f"  [dim]... và {len(entries) - 15} video khác[/]")

    options = [
        ("1", "Tải tất cả — video chất lượng cao nhất (MP4)"),
        ("2", "Tải tất cả — giới hạn độ phân giải"),
        ("3", "Tải tất cả — audio MP3"),
        ("4", "Tải tất cả — audio M4A"),
        ("5", "Tải tất cả — audio Opus"),
        ("6", "Tải tất cả — audio FLAC"),
        ("0", "Quay lại"),
    ]
    for k, label in options:
        console.print(f"  [cyan]{k}[/]) {label}")
    c = ask_choice("Lựa chọn", [k for k, _ in options], "1")
    if c == "0":
        return
    if c == "1":
        extra = video_opts()
    elif c == "2":
        h = ask_choice("Tối đa (2160/1440/1080/720/480/360)", ["2160", "1440", "1080", "720", "480", "360"], "1080")
        extra = video_opts(int(h))
    elif c == "3":
        extra = pick_mp3()
    else:
        extra = audio_opts({"4": "m4a", "5": "opus", "6": "flac"}[c])

    items = Prompt.ask("Chọn video (vd: 1-5,8 — Enter = tất cả)", default="").strip()
    if items:
        extra["playlist_items"] = items
    extra["ignoreerrors"] = True
    if c in ("3", "4", "5", "6"):
        download_audio(url, extra, playlist=True)
    else:
        run_download(url, extra, playlist=True)


def handle_url(url: str) -> None:
    is_mixed = "list=" in url and ("v=" in url or "youtu.be/" in url)
    want_playlist = False
    if is_mixed:
        want_playlist = Prompt.ask(
            "Link có cả video và playlist. Tải [cyan]v[/]ideo này hay cả [cyan]p[/]laylist?",
            choices=["v", "p"], default="v",
        ) == "p"
    with console.status("Đang lấy thông tin..."):
        try:
            info = fetch_info(url, playlist=True if not is_mixed else want_playlist)
        except Exception as e:  # noqa: BLE001 — lỗi mạng, lỗi đọc cookie...
            console.print(f"[red]Không lấy được thông tin:[/] {escape(str(e))}")
            if cookie_browser():
                console.print("[dim]Nếu lỗi do cookie: gõ [bold]cookies[/] để chọn trình duyệt khác hoặc tắt.[/]")
            return
    if info.get("_type") == "playlist":
        playlist_menu(url, info)
    else:
        # link video lẻ: lấy đủ format (extract_flat không ảnh hưởng video lẻ)
        video_menu(url, info)


COMMANDS = ("check", "enhance", "compare", "play", "test", "cookies")


def run_command(args: list[str]) -> bool:
    """Lệnh dạng `check|enhance|compare|play|test|cookies <file>...`. Trả về False nếu không phải lệnh."""
    cmd, rest = args[0].lower(), args[1:]
    if cmd not in COMMANDS:
        return False
    if cmd == "cookies":
        setup_cookies()
        return True
    if cmd == "test":  # kiểm tra tai nghe / loa đang phát
        from ytd import hearing
        hearing.run()
        return True
    band, shift = None, False
    if cmd == "play":  # tuỳ chọn: --filter 20 (chỉ nghe trên 20 kHz) · --shift (dịch xuống cho nghe được)
        from ytd import player
        opts, rest = rest, []
        while opts:
            a = opts.pop(0)
            if a in ("-f", "--filter", "--loc") and opts:
                try:
                    band = player.parse_band(opts.pop(0))
                except ValueError as e:
                    console.print(f"[red]Dải lọc không hợp lệ:[/] {escape(str(e))}")
                    return True
            elif a in ("-s", "--shift"):
                shift = True
            else:
                rest.append(a)
    targets = []
    for a in rest:
        t = Path(a).expanduser()
        if not t.exists():
            console.print(f"[red]Không tìm thấy:[/] {escape(a)}")
            return True
        targets.append(t)
    usage = {"check": "ytd check <file hoặc thư mục> ...", "enhance": "ytd enhance <file> ...",
             "compare": "ytd compare <bản A> [bản B]  — chỉ 1 file thì tự tìm bản gốc / bản Upscale cùng thư mục",
             "play": "ytd play <file> [file ...] [--filter 20] [--shift]  — nhiều file: Tab để chuyển bản; "
                     "--filter: chỉ nghe 1 dải (kHz, vd 20 · -5 · 1-4), --shift: dịch dải đó xuống vùng nghe được"}
    if not targets:
        console.print(f"Cách dùng: {usage[cmd]}")
        return True
    if cmd == "check":
        check_files([f for t in targets for f in analyze.collect_files(t)])
    elif cmd == "enhance":
        for f in [f for t in targets for f in analyze.collect_files(t)]:
            enhance_file(f)
    elif cmd == "compare":
        from ytd import compare
        if len(targets) == 1:
            other = compare.counterpart(targets[0])
            if not other:
                console.print(f"[red]Không tìm thấy bản đối chiếu cho[/] {escape(targets[0].name)} "
                              f"[dim](cần file tên \"…{enhance.SUFFIX}\" hoặc bản gốc cùng thư mục)[/]\n"
                              f"Cách dùng: {usage[cmd]}")
                return True
            targets.append(other)
        compare_files(targets[0], targets[1])
    elif cmd == "play":
        play_files([f for t in targets for f in analyze.collect_files(t)][:9], band, shift)
    return True


HELP = """ytd — tải nhạc/video YouTube chất lượng cao, kiểm tra phổ, nghe so sánh.

  ytd                      mở phiên làm việc (dán link, kéo-thả file, gõ / để xem lệnh)
  ytd <link>               mở phiên và xử lý link ngay
  ytd check <file|thư mục> kiểm tra chất lượng rồi thoát
  ytd play <file> [...]    nghe + xem phổ   (--filter 20 · --shift)
  ytd compare <A> [B]      so sánh bản gốc / bản Upscale
  ytd enhance <file>       upscale dải cao (FlashSR)
  ytd test                 kiểm tra tai nghe / loa
  ytd cookies              đăng nhập YouTube Premium
  ytd --version"""


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in ("-h", "--help", "help"):
        print(HELP)
        return
    if args and args[0] in ("-V", "--version", "version"):
        from ytd import shell
        print(f"ytd {shell.app_version()} · yt-dlp {yt_dlp.version.__version__}")
        return
    try:
        if args and run_command(args):  # lệnh một lần (dùng được trong script) → chạy xong thoát
            return
    except KeyboardInterrupt:
        return
    from ytd import shell
    shell.run(" ".join(shlex.quote(a) if " " in a else a for a in args) or None)


if __name__ == "__main__":
    main()
