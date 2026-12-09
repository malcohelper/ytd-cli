# ytd — tải nhạc YouTube chất lượng cao, ngay trong terminal

`ytd` là một phiên làm việc trong terminal (giống Claude Code): gõ `ytd` một lần, sau đó dán link, gõ lệnh `/...`, bấm Tab để gợi ý — mọi thứ diễn ra trong đó.

```
╭──────────────────────────────────────────────────────────────────────────╮
│  ✻ ytd 0.1.0 — tải nhạc/video YouTube chất lượng cao, kiểm tra & nghe phổ │
│                                                                          │
│  • Dán link YouTube để tải      • Kéo-thả file nhạc để kiểm tra          │
│  • Gõ / để xem lệnh, Tab để gợi ý  • /help xem hết                       │
╰──────────────────────────────────────────────────────────────────────────╯
› https://www.youtube.com/watch?v=...
› /ls
› /play 1 --filter 16
› /test
```

## Tính năng

- **Tải nhạc / video** chất lượng cao nhất có thể (dựa trên [yt-dlp](https://github.com/yt-dlp/yt-dlp)), hỗ trợ cookie YouTube Premium để lấy luồng 256 kbps.
- **`/check`** — phân tích chất lượng thật của file: tần số cắt (cutoff), dải động (DR), peak, clipping + ảnh phổ (spectrogram).
- **`/play`** — trình phát trong terminal, phổ chạy trực tiếp; nhiều file thì Tab để nghe A/B.
  - `--filter 16` chỉ nghe dải ≥ 16 kHz, `--filter 1-4` chỉ nghe 1–4 kHz, `--filter -5` chỉ nghe ≤ 5 kHz.
  - `--shift` dịch dải cao xuống vùng tai nghe được, để "nghe thấy" phần siêu cao tần.
  - Trong lúc phát: `space` dừng · `←/→` tua 5 s · `↑/↓` âm lượng · `Tab`/`1-9` đổi bản · `f` đổi dải lọc · `s` bật/tắt dịch xuống · `l` thang log · `q` thoát.
- **`/test`** — kiểm tra tai nghe / loa: trái–phải có đúng không, tai bạn nghe tới bao nhiêu kHz, thiết bị có đang bị tụt về chế độ gọi Bluetooth không. Kết quả được lưu và trình phát sẽ dùng nó để gợi ý.
- **`/enhance`** — tái tạo dải cao bị cắt bằng AI (FlashSR) và **`/compare`** bản gốc với bản AI.

## Cài đặt

**macOS / Linux — một dòng:**

```bash
curl -fsSL https://raw.githubusercontent.com/malcohelper/ytd-cli/main/install.sh | bash
```

Script sẽ cài [uv](https://docs.astral.sh/uv/) nếu chưa có, cài `ytd`, và nhắc cài `ffmpeg` + `deno` nếu thiếu.

**Hoặc tự cài bằng uv:**

```bash
uv tool install --python 3.12 git+https://github.com/malcohelper/ytd-cli
brew install ffmpeg deno        # macOS
```

Yêu cầu:

| Thành phần | Để làm gì |
|---|---|
| Python ≥ 3.12 | uv tự tải nếu máy chưa có |
| `ffmpeg` | ghép / chuyển định dạng, đọc file khi phát |
| `deno` (hoặc `node` / `bun`) | yt-dlp cần để giải mã luồng YouTube |
| PortAudio (chỉ Linux) | phát âm thanh: `sudo apt install libportaudio2` |

Cập nhật: gõ `/update` trong ytd (hoặc `uv tool upgrade ytd`). Gỡ: `uv tool uninstall ytd`.

## Cách dùng

```bash
ytd                 # mở phiên làm việc
ytd <link>          # mở phiên và tải luôn link này
ytd check a.m4a     # chạy một lệnh rồi thoát (check · play · compare · enhance · test · cookies)
ytd --version
```

Trong phiên:

| Lệnh | Việc |
|---|---|
| *dán link* | tải về |
| `/ls [từ khoá]` | liệt kê file đã tải, đánh số để dùng lại |
| `/check [file\|số]` | phân tích chất lượng + ảnh phổ |
| `/play [file\|số ...] [--filter 20] [--shift]` | nghe + xem phổ |
| `/compare [A] [B]` | so sánh bản gốc với bản AI |
| `/enhance [file\|số]` | kéo phổ bằng AI |
| `/test` | kiểm tra tai nghe / loa |
| `/cookies` | đăng nhập YouTube Premium (lấy cookie trình duyệt) |
| `/dir [thư mục]` | xem / đổi thư mục lưu |
| `/open` | mở thư mục lưu |
| `/update` | cập nhật ytd + yt-dlp |
| `/help`, `/clear`, `/quit` | |

Mẹo:

- Gõ `/` để hiện menu lệnh, **Tab** để gợi ý tên file (gõ không dấu cũng được: `khan` → *Chiếc Khăn Piêu…*).
- Không ghi file thì lệnh dùng file mới tải gần nhất; `/ls` rồi dùng số thứ tự: `/play 1 3`.
- `↑/↓` xem lại lệnh cũ · `Ctrl-C` huỷ lệnh đang chạy · `Ctrl-C` hai lần hoặc `Ctrl-D` để thoát.

File được lưu ở `~/Downloads/ytd` (đổi bằng `/dir`). Cấu hình và lịch sử lệnh ở `~/.config/ytd/`.

## Lưu ý

- **`/enhance`** tải model FlashSR (~3–4 GB) ở lần chạy đầu. Phần dải cao do AI **tạo ra**, không phải âm thanh gốc bị mất được khôi phục.
- **`/test`** chỉ là phép thử nhanh để biết tai nghe/loa và tai bạn nghe tới đâu, **không phải** kiểm tra thính lực y khoa. Giữ âm lượng vừa phải.
- Chỉ tải nội dung bạn có quyền sử dụng; tôn trọng bản quyền và điều khoản của YouTube.

## Phát triển

```bash
git clone https://github.com/malcohelper/ytd-cli && cd ytd-cli
./ytd               # chạy thẳng từ mã nguồn (uv run), file lưu vào ./downloads
```

## Giấy phép

MIT — xem [LICENSE](LICENSE).
