# ytd

<p>
  <a href="https://github.com/malcohelper/ytd-cli/releases"><img alt="release" src="https://img.shields.io/github/v/release/malcohelper/ytd-cli?color=d946ef"></a>
  <img alt="python" src="https://img.shields.io/badge/python-3.12%2B-3776ab">
  <img alt="platform" src="https://img.shields.io/badge/macOS%20%7C%20Linux-terminal-222">
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/malcohelper/ytd-cli?color=22c55e"></a>
</p>

**Tải nhạc YouTube chất lượng cao, rồi đo phổ và nghe so sánh A/B ngay trong terminal.**

Nhạc tải từ YouTube thật ra chỉ tới bao nhiêu kHz? Bản "upscale" có thật sự thêm được gì không? Tai nghe của bạn nghe được tới đâu? Thường phải ghép nhiều công cụ mới trả lời được. `ytd` gộp tất cả vào **một phiên làm việc trong terminal**: gõ `ytd` một lần, dán link, gõ lệnh `/...`, bấm Tab để gợi ý.

<p align="center">
  <a href="https://malcohelper.github.io/ytd-cli/demo.webm"><img src="docs/demo.gif" alt="ytd: menu lệnh, /ls, nghe A/B bản gốc với bản Upscale, lọc dải ≥ 16 kHz và dịch xuống để nghe" width="100%"></a>
  <br><sub>▶ <a href="https://malcohelper.github.io/ytd-cli/demo.webm">Xem video nét (WebM, 25 giây)</a></sub>
</p>

## Mục lục

- [Tính năng](#tính-năng)
- [Ảnh chụp thực tế](#ảnh-chụp-thực-tế)
- [Cài đặt](#cài-đặt)
- [Cách dùng](#cách-dùng)
- [Cấu hình](#cấu-hình)
- [Lưu ý](#lưu-ý)
- [Đóng góp](#đóng-góp)
- [Giấy phép](#giấy-phép)

## Tính năng

- **Tải nhạc / video** ở chất lượng cao nhất có thể, dựa trên [yt-dlp](https://github.com/yt-dlp/yt-dlp). Hỗ trợ cookie YouTube Premium để lấy luồng 256 kbps.
- **`/check`**: đo chất lượng thật của file, gồm tần số cắt (cutoff), độ to (LUFS), dải động (DR), true peak, clipping, kèm ảnh phổ (spectrogram).
- **`/play`**: trình phát trong terminal với phổ chạy trực tiếp; mở nhiều file thì `Tab` để nghe A/B đúng vị trí đang nghe.
  - `--filter 16` chỉ nghe dải ≥ 16 kHz · `--filter 1-4` chỉ nghe 1–4 kHz · `--filter -5` chỉ nghe ≤ 5 kHz.
  - `--shift` dịch dải cao xuống vùng tai nghe được, để "nghe thấy" phần siêu cao tần.
- **`/compare`**: so bản gốc với bản Upscale. Có phổ trung bình, hai ảnh phổ và null test (trừ hai bản cho nhau) để biết bản Upscale có làm thay đổi phần gốc không.
- **`/enhance`**: upscale — tái tạo dải cao bị cắt bằng FlashSR, lưu thành `<tên> [upscaled].flac`.
- **`/test`**: kiểm tra tai nghe / loa: trái–phải, tần số cao nhất tai bạn còn nghe, âm trầm thấp nhất. Có cảnh báo khi tai nghe Bluetooth bị tụt về chế độ gọi. Kết quả được lưu để `/play` gợi ý khi lọc dải.
- **Phiên làm việc kiểu REPL**: menu lệnh khi gõ `/`, gợi ý tên file bằng Tab (gõ không dấu cũng được), lịch sử lệnh, đánh số file để dùng lại.

## Ảnh chụp thực tế

Các ảnh dưới đây là **output thật** của `ytd` trên một bài tải từ YouTube, không chỉnh sửa. Chúng được tạo lại bằng [`docs/shots.py`](docs/shots.py).

### `/check`: file YouTube chỉ tới 20.2 kHz

Opus 283 kbps của YouTube: dải cao bị cắt ở **20.2 kHz**, master **−8.5 LUFS**, **DR6** (nén mạnh), **0.06% clipping**.

<img src="docs/check.png" alt="ytd check: thông tin bài, đo đạc, ảnh phổ có vạch cắt 20.2 kHz và kết luận" width="100%">

### `/compare`: bản Upscale thêm được gì?

Phổ trung bình tô màu phần **chỉ bản Upscale có** (20.2 → 24 kHz). Null test bên dưới vạch cắt cho thấy phần nhạc gốc **giống hệt** (khác nhau −132 dB): Upscale chỉ thêm vào, không động vào phần gốc.

<img src="docs/compare.png" alt="ytd compare: bảng so sánh A/B, phổ trung bình, hai ảnh phổ và kết luận null test" width="100%">

### `/test`: tai nghe và tai bạn nghe tới đâu

Kiểm tra trái/phải, âm cao nhất (đo lên-xuống hai lượt) và âm trầm thấp nhất trong khoảng 2 phút, kèm cảnh báo micro Bluetooth.

<img src="docs/test.png" alt="ytd test: kiểm tra trái/phải, âm cao 17.1 kHz, âm trầm 30 Hz, cảnh báo micro Bluetooth" width="100%">

## Cài đặt

### Yêu cầu

| Thành phần | Để làm gì |
|---|---|
| macOS hoặc Linux | Windows: _[cần bổ sung: chưa kiểm tra]_ |
| Python ≥ 3.12 | uv tự tải nếu máy chưa có |
| [`uv`](https://docs.astral.sh/uv/) | cài và chạy `ytd` (script cài đặt tự cài nếu thiếu) |
| `ffmpeg` | ghép / chuyển định dạng, đọc file khi phát |
| `deno` (hoặc `node` / `bun`) | yt-dlp cần để giải mã luồng YouTube |
| PortAudio (chỉ Linux) | phát âm thanh |

### Cách 1: script một dòng (khuyên dùng)

```bash
curl -fsSL https://raw.githubusercontent.com/malcohelper/ytd-cli/main/install.sh | bash
```

Script cài `uv` nếu chưa có, cài `ytd`, cài `ffmpeg` + `deno` qua Homebrew trên macOS (trên Linux thì nhắc bạn tự cài).

### Cách 2: cài thủ công bằng uv

```bash
uv tool install --python 3.12 git+https://github.com/malcohelper/ytd-cli
```

Cài các phụ thuộc hệ thống:

```bash
# macOS
brew install ffmpeg deno

# Linux (Debian/Ubuntu)
sudo apt install ffmpeg libportaudio2
# deno: xem https://deno.com
```

### Cập nhật / gỡ cài đặt

```bash
uv tool upgrade ytd      # hoặc gõ /update trong ytd
uv tool uninstall ytd
```

### Chạy từ mã nguồn

```bash
git clone https://github.com/malcohelper/ytd-cli && cd ytd-cli
./ytd                    # chạy qua uv run, file lưu vào ./downloads
```

## Cách dùng

### Bắt đầu nhanh

```bash
ytd                                              # mở phiên làm việc
```

Trong phiên, dán link rồi dùng số thứ tự từ `/ls`:

```text
❯ https://www.youtube.com/watch?v=...
❯ /ls
❯ /check 1
❯ /enhance 1
❯ /compare 1
❯ /play 1 2 --filter 16
```

### Lệnh một lần (dùng được trong script)

```bash
ytd <link>                 # mở phiên và tải luôn link này
ytd check <file|thư mục>   # kiểm tra chất lượng rồi thoát
ytd play <file> [...]      # nghe + xem phổ (--filter 20 · --shift)
ytd compare <A> [B]        # so sánh bản gốc / bản Upscale
ytd enhance <file>         # upscale dải cao (FlashSR)
ytd test                   # kiểm tra tai nghe / loa
ytd cookies                # đăng nhập YouTube Premium
ytd --version
```

### Lệnh trong phiên

| Lệnh | Việc |
|---|---|
| *dán link* | tải về |
| `/ls [từ khoá]` | liệt kê file đã tải, đánh số để dùng lại |
| `/check [file\|số]` | phân tích chất lượng + ảnh phổ |
| `/play [file\|số ...] [--filter 20] [--shift]` | nghe + xem phổ |
| `/compare [A] [B]` | so sánh bản gốc với bản Upscale |
| `/enhance [file\|số]` | upscale dải cao (FlashSR) |
| `/test` | kiểm tra tai nghe / loa |
| `/cookies` | đăng nhập YouTube Premium (lấy cookie trình duyệt) |
| `/dir [thư mục]` | xem / đổi thư mục lưu |
| `/open` | mở thư mục lưu |
| `/update` | cập nhật ytd + yt-dlp |
| `/help` · `/clear` · `/quit` | trợ giúp · xoá màn hình · thoát |

### Phím tắt

| Ở đâu | Phím |
|---|---|
| Phiên làm việc | `/` menu lệnh · `Tab` gợi ý · `↑/↓` lệnh cũ · `Ctrl-C` huỷ lệnh · `Ctrl-C` ×2 hoặc `Ctrl-D` thoát |
| Trình phát `/play` | `Space` dừng/phát · `←/→` tua 5 s · `↑/↓` âm lượng · `Tab`/`1-9` đổi bản · `f` dải lọc · `s` dịch xuống · `l` thang log · `q` thoát |

Không ghi tên file thì lệnh dùng file mới tải gần nhất.

## Cấu hình

### Tệp và thư mục

| Đường dẫn | Nội dung |
|---|---|
| `~/.config/ytd/config.json` | cấu hình (xem bảng dưới) |
| `~/.config/ytd/history` | lịch sử lệnh của phiên |
| `~/.local/share/ytd/` | mã nguồn, môi trường và model FlashSR cho `/enhance` |

### Khoá trong `config.json`

Thường không cần sửa tay; các lệnh trong phiên tự ghi.

| Khoá | Đặt bằng | Mặc định | Mô tả |
|---|---|---|---|
| `download_dir` | `/dir` | `~/Downloads/ytd` (chạy từ mã nguồn: `./downloads`) | thư mục lưu file |
| `cookies_browser` | `/cookies` | không có | trình duyệt lấy cookie YouTube Premium |
| `hearing` | `/test` | không có | kết quả kiểm tra tai nghe, lưu theo từng thiết bị |

### Biến môi trường

| Biến | Mặc định | Mô tả |
|---|---|---|
| `YTD_NO_AUDIO` | chưa đặt | không mở thiết bị âm thanh (phát im lặng). `quiet` = như trên nhưng không hiện cảnh báo |
| `YTD_DEVICE` | `mps` nếu có, không thì `cpu` | thiết bị PyTorch cho `/enhance` |
| `YTD_NO_FAST` | chưa đặt | tắt các tối ưu tốc độ của vocoder FlashSR (kết quả như nhau) |
| `YTD_DEBUG` | chưa đặt | in traceback đầy đủ khi một lệnh lỗi |

## Lưu ý

- **`/enhance`** tải model FlashSR (~3–4 GB) ở lần chạy đầu. Phần dải cao là âm **tái tạo**, không phải âm thanh gốc bị mất được khôi phục. File đã tạo với tên cũ `[AI upscaled]` vẫn được nhận ra.
- **`/test`** chỉ là phép thử nhanh, **không phải** kiểm tra thính lực y khoa. Giữ âm lượng vừa phải.
- Chỉ tải nội dung bạn có quyền sử dụng; tôn trọng bản quyền và điều khoản của YouTube.

## Đóng góp

Mọi đóng góp đều được chào đón: báo lỗi hoặc đề xuất qua [Issues](https://github.com/malcohelper/ytd-cli/issues), gửi thay đổi qua Pull Request.

1. Fork repo và tạo nhánh mới.
2. Chạy thử từ mã nguồn bằng `./ytd`.
3. Kiểm tra lỗi cú pháp/import: `uvx ruff check --select F,E9 src`.
4. Mở Pull Request mô tả thay đổi.

Quy ước code và quy trình review: _[cần bổ sung]_

Ảnh và video trong README được quay tự động từ `ytd` thật (không phát tiếng). Sau khi đổi giao diện, quay lại bằng:

```bash
uv run --no-project --with pyte --with pillow --with fonttools python docs/shots.py   # demo check compare test
```

## Giấy phép

MIT. Xem [LICENSE](LICENSE).
