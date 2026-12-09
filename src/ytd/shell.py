"""Phiên làm việc tương tác — mở `ytd` một lần rồi làm mọi thứ bên trong.

Dán link YouTube → tải · kéo-thả file → kiểm tra · gõ / → danh sách lệnh (Tab để gợi ý).
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.styles import Style
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from ytd import analyze, cli, enhance
from ytd.cli import console

REPO_URL = "https://github.com/malcohelper/ytd-cli"
HISTORY = cli.CONFIG_PATH.parent / "history"

# tên: (tham số, mô tả)
COMMANDS: dict[str, tuple[str, str]] = {
    "help": ("", "xem các lệnh"),
    "ls": ("[từ khoá]", "liệt kê file đã tải, đánh số để dùng lại (vd /play 3)"),
    "check": ("[file|số ...]", "phân tích chất lượng + ảnh phổ"),
    "play": ("[file|số ...] [--filter 20] [--shift]", "nghe + xem phổ chạy trực tiếp, nhiều file thì Tab để A/B"),
    "compare": ("[A] [B]", "so sánh bản gốc với bản Upscale (1 file thì tự tìm bản kia)"),
    "enhance": ("[file|số ...]", "upscale dải cao (FlashSR) — tái tạo dải cao bị cắt"),
    "test": ("", "kiểm tra tai nghe / loa: trái-phải, nghe tới bao nhiêu kHz"),
    "cookies": ("", "đăng nhập YouTube Premium (lấy cookie trình duyệt)"),
    "dir": ("[thư mục]", "xem / đổi thư mục lưu file"),
    "open": ("", "mở thư mục lưu trong Finder"),
    "update": ("", "cập nhật ytd + yt-dlp lên bản mới nhất"),
    "clear": ("", "xoá màn hình"),
    "quit": ("", "thoát (hoặc Ctrl-D)"),
}
ALIASES = {"exit": "quit", "q": "quit", "h": "help", "?": "help", "cookie": "cookies", "premium": "cookies",
           "login": "cookies", "cls": "clear", "list": "ls", "cd": "dir"}
FILE_CMDS = ("check", "play", "compare", "enhance")
PLAY_OPTS = ("--filter", "--shift")

STYLE = Style.from_dict({
    "prompt": "ansicyan bold",
    "bottom-toolbar": "noreverse #888888",
    "placeholder": "#666666 italic",
    "completion-menu.completion": "bg:#262626 #d0d0d0",
    "completion-menu.completion.current": "bg:#005f87 #ffffff",
    "completion-menu.meta.completion": "bg:#1c1c1c #808080",
    "completion-menu.meta.completion.current": "bg:#005f87 #d0d0d0",
})


def app_version() -> str:
    try:
        return version("ytd")
    except PackageNotFoundError:
        return "dev"


def quote(s: str) -> str:
    return f'"{s}"' if (" " in s or "'" in s) and '"' not in s else shlex.quote(s)


def downloads() -> list[Path]:
    """File âm thanh/video trong thư mục lưu, mới nhất trước."""
    d = cli.DOWNLOAD_DIR
    if not d.is_dir():
        return []
    files = analyze.collect_files(d)
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def fold(s: str) -> str:
    """Bỏ dấu + chữ thường để tìm tên file: "khan" khớp "Khăn", "da lat" khớp "Đà Lạt"."""
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(cli.DOWNLOAD_DIR))
    except ValueError:
        return str(p)


# ───────────────────────────── gợi ý khi gõ ─────────────────────────────

class YtdCompleter(Completer):
    def __init__(self, shell: Shell):
        self.shell = shell

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        if " " not in text:  # đang gõ tên lệnh
            for name, (args, desc) in COMMANDS.items():
                if name.startswith(text[1:].lower()):
                    yield Completion(f"/{name} " if args else f"/{name}", -len(text), display=f"/{name}",
                                     display_meta=desc)
            return
        cmd = ALIASES.get(text[1:text.index(" ")].lower(), text[1:text.index(" ")].lower())
        token = current_token(text)
        if cmd == "dir":
            yield from path_completions(token, dirs_only=True)
            return
        if cmd not in FILE_CMDS:
            return
        bare = token.lstrip("\"'")
        if cmd == "play" and bare.startswith("-"):
            for o in PLAY_OPTS:
                if o.startswith(bare):
                    yield Completion(o + " ", -len(token), display_meta="chỉ nghe 1 dải tần (kHz)" if o == "--filter"
                                     else "dịch dải đã lọc xuống vùng tai nghe được")
            return
        if bare.startswith(("/", "~", ".")):
            yield from path_completions(token)
            return
        key = fold(bare)
        for p in downloads()[:300]:  # file đã tải: khớp bất kỳ đoạn nào trong tên, không cần gõ dấu
            r = rel(p)
            if key in fold(r):
                yield Completion(quote(r) + " ", -len(token), display=r,
                                 display_meta=f"{cli.human_size(p.stat().st_size)} · {time.strftime('%d/%m', time.localtime(p.stat().st_mtime))}")


def current_token(text: str) -> str:
    """Tham số đang gõ dở (tính cả dấu nháy mở chưa đóng)."""
    quote_at, q = -1, None
    for i, ch in enumerate(text):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q, quote_at = ch, i
    if q:
        return text[quote_at:]
    return text[text.rfind(" ") + 1:]


def path_completions(token: str, dirs_only: bool = False):
    raw = token.lstrip("\"'")
    base = Path(raw).expanduser()
    folder, prefix = (base, "") if raw.endswith("/") else (base.parent, base.name)
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return
    for e in entries:
        if e.name.startswith(".") and not prefix.startswith("."):
            continue
        if not e.name.lower().startswith(prefix.lower()) or (dirs_only and not e.is_dir()):
            continue
        shown = raw[:len(raw) - len(prefix)] + e.name + ("/" if e.is_dir() else "")
        yield Completion(quote(shown) if not e.is_dir() else (f'"{shown}' if " " in shown else shown),
                         -len(token), display=e.name + ("/" if e.is_dir() else ""))


# ───────────────────────────── phiên ─────────────────────────────

class Shell:
    def __init__(self):
        self.listing: list[Path] = []  # kết quả /ls gần nhất → /play 3
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        self.session = PromptSession(history=FileHistory(str(HISTORY)), completer=YtdCompleter(self),
                                     complete_while_typing=True, style=STYLE, bottom_toolbar=self.toolbar,
                                     reserve_space_for_menu=6)

    # ----- giao diện
    def toolbar(self):
        b = cli.cookie_browser()
        prem = f" · cookie {b} (Premium)" if b else ""
        return HTML(f" <b>/</b> lệnh · <b>Tab</b> gợi ý · <b>↑</b> lịch sử · <b>Ctrl-D</b> thoát"
                    f"   │  lưu vào {short(cli.DOWNLOAD_DIR)}{prem}")

    def welcome(self) -> None:
        b = cli.cookie_browser()
        console.print(Panel.fit(
            f"[bold cyan]✻ ytd[/] [dim]{app_version()}[/] — tải nhạc/video YouTube chất lượng cao, kiểm tra & nghe phổ\n\n"
            f"[dim]Thư mục lưu:[/] {short(cli.DOWNLOAD_DIR)}\n"
            f"[dim]Premium:[/]     " + (f"[magenta]cookie {b}[/]" if b else "chưa đăng nhập — gõ [bold]/cookies[/]") + "\n\n"
            "[dim]•[/] Dán [bold]link YouTube[/] để tải      [dim]•[/] Kéo-thả [bold]file nhạc[/] để kiểm tra\n"
            "[dim]•[/] Gõ [bold]/[/] để xem lệnh, [bold]Tab[/] để gợi ý  [dim]•[/] [bold]/help[/] xem hết",
            border_style="cyan", padding=(1, 2)))
        if not shutil.which("ffmpeg"):
            console.print("[yellow]⚠ Chưa có ffmpeg — ghép video/audio, convert và phân tích sẽ không chạy. "
                          "Cài: [bold]brew install ffmpeg[/][/]")
        if not any(shutil.which(js) for js in ("deno", "node", "bun")):
            console.print("[yellow]⚠ Chưa có deno/node — YouTube cần nó để mở khoá link tải, thiếu thì nhiều video "
                          "chỉ còn chất lượng thấp. Cài: [bold]brew install deno[/][/]")

    def help(self) -> None:
        t = Table(box=None, padding=(0, 2), show_header=False)
        t.add_column(style="bold cyan", no_wrap=True)
        t.add_column(style="dim")
        t.add_column()
        for name, (args, desc) in COMMANDS.items():
            t.add_row(f"/{name}", escape(args), escape(desc))
        console.print(t)
        console.print("\n[dim]Không cần lệnh:[/] dán link YouTube → menu tải · kéo-thả file/thư mục → kiểm tra chất lượng\n"
                      "[dim]Chọn file:[/] tên file (Tab để gợi ý từ thư mục lưu), đường dẫn, hoặc số thứ tự trong "
                      "[bold]/ls[/]; bỏ trống = file mới tải gần nhất\n"
                      "[dim]Huỷ việc đang chạy:[/] Ctrl-C (vẫn ở lại trong ytd)")

    # ----- vòng lặp
    def run(self, first: str | None = None) -> None:
        self.welcome()
        last_ctrl_c = 0.0
        while True:
            if first:
                text, first = first, None
                console.print(f"[bold cyan]❯[/] {escape(text)}")
            else:
                try:
                    text = self.session.prompt([("class:prompt", "❯ ")], placeholder=HTML(
                        "<placeholder>dán link YouTube, kéo-thả file, hoặc gõ / để xem lệnh</placeholder>"))
                except KeyboardInterrupt:
                    if time.monotonic() - last_ctrl_c < 2:
                        break
                    last_ctrl_c = time.monotonic()
                    console.print("[dim]Ctrl-C lần nữa (hoặc /quit) để thoát[/]")
                    continue
                except EOFError:
                    break
            text = text.strip()
            if not text:
                continue
            try:
                if self.dispatch(text) is False:
                    break
            except KeyboardInterrupt:
                console.print("\n[yellow]Đã huỷ.[/]")
            except Exception as e:  # không để 1 lỗi làm văng cả phiên
                console.print(f"[red]Lỗi:[/] {escape(str(e))}")
                if os.environ.get("YTD_DEBUG"):
                    console.print_exception()
            console.print()
        console.print("[dim]Bye 👋[/]")

    def dispatch(self, text: str) -> bool | None:
        if text.startswith(("http://", "https://", "www.", "youtu.be/", "youtube.com/", "music.youtube.com/")):
            cli.handle_url(text if text.startswith("http") else "https://" + text)
            return None
        word = text.split(maxsplit=1)[0]
        name = word[1:] if word.startswith("/") else word
        name = ALIASES.get(name.lower(), name.lower())
        if name in COMMANDS and (word.startswith("/") or name in cli.COMMANDS or name == "quit"):
            try:
                args = shlex.split(text)[1:]
            except ValueError:
                console.print("[red]Thiếu dấu nháy đóng.[/]")
                return None
            return self.command(name, args)
        if word.startswith("/") and not Path(word).exists():
            console.print(f"[red]Không có lệnh {escape(word)}[/] — gõ [bold]/help[/] để xem lệnh")
            return None
        if path := cli.parse_path(text):  # kéo-thả file/thư mục
            cli.check_files(analyze.collect_files(path))
            return None
        console.print("[red]Không hiểu.[/] Dán link YouTube, kéo-thả file, hoặc gõ [bold]/help[/]")
        return None

    # ----- các lệnh
    def command(self, name: str, args: list[str]) -> bool | None:
        if name == "quit":
            return False
        if name == "help":
            self.help()
        elif name == "clear":
            console.clear()
        elif name == "ls":
            self.ls(" ".join(args))
        elif name == "dir":
            self.set_dir(" ".join(args))
        elif name == "open":
            cli.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(cli.DOWNLOAD_DIR)])
        elif name == "update":
            self.update()
        elif name == "test":
            from ytd import hearing
            hearing.run()
        elif name == "cookies":
            cli.setup_cookies()
        elif name in FILE_CMDS:
            if (resolved := self.resolve(name, args)) is not None:
                cli.run_command([name, *resolved])
        return None

    def resolve(self, cmd: str, args: list[str]) -> list[str] | None:
        """Số thứ tự (/ls) · tên file trong thư mục lưu · đường dẫn → đường dẫn thật. Trống → file mới nhất."""
        out, files, i = [], 0, 0
        while i < len(args):
            a = args[i]
            i += 1
            if a.startswith("-"):
                out.append(a)
                if a in ("-f", "--filter", "--loc") and i < len(args):
                    out.append(args[i])
                    i += 1
                continue
            p = self.find(a)
            if p is None:
                console.print(f"[red]Không tìm thấy:[/] {escape(a)}  [dim](gõ /ls để xem file đã tải)[/]")
                return None
            out.append(str(p))
            files += 1
        if not files:
            recent = downloads()
            if not recent:
                console.print(f"Chưa có file nào trong {short(cli.DOWNLOAD_DIR)}. Cách dùng: "
                              f"[bold]/{cmd} {COMMANDS[cmd][0]}[/]")
                return None
            pick = recent[0]  # compare với 1 file tự tìm bản gốc / bản Upscale tương ứng
            console.print(f"[dim]→ file mới nhất: {escape(rel(pick))}[/]")
            out.insert(0, str(pick))
        return out

    def find(self, a: str) -> Path | None:
        if a.isdigit() and self.listing and 1 <= int(a) <= len(self.listing):
            return self.listing[int(a) - 1]
        for cand in (Path(a).expanduser(), cli.DOWNLOAD_DIR / a):
            if cand.exists():
                return cand
        if a.isdigit():
            recent = downloads()  # chưa /ls lần nào: đánh số theo /ls mặc định
            if 1 <= int(a) <= len(recent):
                return recent[int(a) - 1]
        hits = [p for p in downloads() if fold(a) in fold(p.name)]
        return hits[0] if len(hits) == 1 else None

    def ls(self, query: str = "") -> None:
        files = [p for p in downloads() if fold(query) in fold(rel(p))]
        self.listing = files
        if not files:
            console.print(f"[dim]Không có file nào{' khớp “' + escape(query) + '”' if query else ''} trong "
                          f"{short(cli.DOWNLOAD_DIR)}[/]")
            return
        t = Table(box=None, padding=(0, 1), show_header=False)
        # cột phụ có độ rộng cố định để tên dài chỉ cắt cột tên, không làm mất số thứ tự/dung lượng/ngày
        idx_w = len(str(min(len(files), 50)))
        t.add_column(style="bold cyan", justify="right", width=idx_w)
        t.add_column(overflow="ellipsis", no_wrap=True, max_width=max(10, console.width - idx_w - 9 - 11 - 8 - 1))
        t.add_column(style="dim", justify="right", no_wrap=True, width=9)
        t.add_column(style="dim", no_wrap=True, width=11)
        for i, p in enumerate(files[:50], 1):
            st = p.stat()
            name = rel(p)
            style = "magenta" if enhance.is_upscaled_name(name) else ""
            t.add_row(str(i), f"[{style}]{escape(name)}[/]" if style else escape(name), cli.human_size(st.st_size),
                      time.strftime("%d/%m %H:%M", time.localtime(st.st_mtime)))
        console.print(t)
        more = f" (còn {len(files) - 50} file nữa — thêm từ khoá để lọc: /ls tên)" if len(files) > 50 else ""
        console.print(f"[dim]{len(files)} file{more} · dùng số thứ tự: /play 1 · /check 1 · /compare 1[/]")

    def set_dir(self, arg: str) -> None:
        if not arg:
            console.print(f"Thư mục lưu: [bold]{escape(str(cli.DOWNLOAD_DIR))}[/]  [dim](đổi: /dir <thư mục>)[/]")
            return
        d = Path(arg.strip("\"'")).expanduser().resolve()
        if d.exists() and not d.is_dir():
            console.print(f"[red]Không phải thư mục:[/] {escape(str(d))}")
            return
        d.mkdir(parents=True, exist_ok=True)
        cfg = cli.load_config()
        cfg["download_dir"] = str(d)
        cli.save_config(cfg)
        cli.DOWNLOAD_DIR = d
        self.listing = []
        console.print(f"[green]✔[/] Từ giờ lưu vào [bold]{escape(str(d))}[/]")

    def update(self) -> None:
        uv = shutil.which("uv")
        tool = (Path(sys.prefix) / "uv-receipt.toml").exists()  # cài bằng `uv tool install`
        if not (uv and tool):
            console.print("[dim]ytd đang chạy từ mã nguồn — cập nhật bằng: git pull && uv sync[/]")
            return
        console.print("Đang cập nhật ytd + yt-dlp...")
        r = subprocess.run([uv, "tool", "upgrade", "ytd"])
        if r.returncode == 0:
            console.print("[green]✔ Xong.[/] Thoát rồi mở lại [bold]ytd[/] để dùng bản mới.")
        else:
            console.print(f"[red]Cập nhật lỗi.[/] Thử chạy tay: uv tool install --force git+{REPO_URL}")


def short(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home):] if s.startswith(home) else s


def run(first: str | None = None) -> None:
    Shell().run(first)
