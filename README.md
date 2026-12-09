# ytd — tải nhạc YouTube chất lượng cao, ngay trong terminal

<p align="center">
  <a href="https://github.com/malcohelper/ytd-cli/releases"><img alt="release" src="https://img.shields.io/github/v/release/malcohelper/ytd-cli?color=d946ef"></a>
  <img alt="python" src="https://img.shields.io/badge/python-3.12%2B-3776ab">
  <img alt="platform" src="https://img.shields.io/badge/macOS%20%7C%20Linux-terminal-222">
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/malcohelper/ytd-cli?color=22c55e"></a>
</p>

`ytd` là một phiên làm việc trong terminal (giống Claude Code): gõ `ytd` một lần, sau đó dán link, gõ lệnh `/...`, bấm Tab để gợi ý — mọi thứ diễn ra trong đó.

<p align="center">
  <a href="https://malcohelper.github.io/ytd-cli/demo.webm"><img src="docs/demo.gif" alt="ytd: menu lệnh, /ls, nghe A/B bản gốc với bản AI, lọc dải ≥ 16 kHz và dịch xuống để nghe" width="100%"></a>
  <br><sub>▶ <a href="https://malcohelper.github.io/ytd-cli/demo.webm">Xem video nét (WebM, 25 giây)</a></sub>
</p>

> **Nhạc YouTube của bạn thật ra chỉ tới bao nhiêu kHz? Bản "AI upscale" có thật sự thêm gì không? Tai nghe của bạn nghe được tới đâu?**
> `ytd` tải về rồi **đo và cho bạn nghe tận tai**: phổ, vách cắt, dải động, so A/B, lọc riêng dải siêu cao.

```bash
curl -fsSL https://raw.githubusercontent.com/malcohelper/ytd-cli/main/install.sh | bash
ytd
```

## Xem thực tế

Tất cả ảnh dưới đây là **output thật** của `ytd` trên một bài tải từ YouTube, không chỉnh sửa (tạo lại bằng [`docs/shots.py`](docs/shots.py)).

### `/check`: file YouTube thật ra chỉ tới 20.2 kHz

Phát hiện vách cắt của codec, độ to (LUFS), dải động (DR), true peak và clipping, kèm ảnh phổ ngay trong terminal.
Ví dụ này là Opus 283 kbps của YouTube: dải cao bị cắt ở **20.2 kHz**, master **−8.5 LUFS**, **DR6** (nén mạnh), có **0.06% clipping**.

<img src="docs/check.png" alt="ytd check: thông tin bài, đo đạc, ảnh phổ có vạch cắt 20.2 kHz và kết luận" width="100%">

### `/compare`: bản AI thêm được gì, và có làm hỏng phần gốc không?

So bản gốc với bản `/enhance` (FlashSR). Phổ trung bình tô màu phần **chỉ B có** (AI tạo thêm 20.2 → 24 kHz).
**Null test** bên dưới vạch cắt cho thấy phần nhạc gốc **giống hệt** (khác nhau −132 dB). AI chỉ thêm vào chứ không động vào phần gốc.

<img src="docs/compare.png" alt="ytd compare: bảng so sánh A/B, phổ trung bình, hai ảnh phổ và kết luận null test" width="100%">

### `/play`: nghe A/B, lọc dải, dịch xuống

Phổ chạy trực tiếp; `Tab` đổi giữa các bản đúng vị trí đang nghe. `f 16` chỉ nghe dải ≥ 16 kHz, còn `s` dịch dải đó xuống vùng tai nghe được, để tự nghe xem phần AI tạo ra *nghe* như thế nào (xem GIF ở đầu trang).

### `/test`: tai nghe và tai bạn nghe tới đâu

Khoảng 2 phút: kiểm tra trái/phải, tần số cao nhất bạn còn nghe được (đo lên-xuống hai lượt), âm trầm thấp nhất. Có cảnh báo khi tai nghe Bluetooth đang làm micro mặc định (sẽ tụt về chế độ gọi, nhạc chỉ còn ~8–12 kHz).
Kết quả được lưu, và `/play` dùng nó để gợi ý khi bạn lọc dải cao hơn mức tai mình nghe được.

<img src="docs/test.png" alt="ytd test: kiểm tra trái/phải, âm cao 17.1 kHz, âm trầm 30 Hz, cảnh báo micro Bluetooth" width="100%">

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

Ảnh/GIF trong README được quay tự động từ `ytd` thật (pty + pyte, không phát tiếng):

```bash
uv run --no-project --with pyte --with pillow --with fonttools python docs/shots.py   # demo check compare test
```

## Giấy phép

MIT — xem [LICENSE](LICENSE).
