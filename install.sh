#!/usr/bin/env bash
# Cài ytd: curl -fsSL https://raw.githubusercontent.com/malcohelper/ytd-cli/main/install.sh | bash
set -euo pipefail

REPO="git+https://github.com/malcohelper/ytd-cli"
say()  { printf '\033[1;36m›\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!\033[0m %s\n' "$*"; }

if ! command -v uv >/dev/null 2>&1; then
  say "Cài uv (trình quản lý Python)…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

say "Cài ytd…"
uv tool install --force --python 3.12 "$REPO"
uv tool update-shell >/dev/null 2>&1 || true

missing=()
command -v ffmpeg >/dev/null 2>&1 || missing+=(ffmpeg)
if ! command -v deno >/dev/null 2>&1 && ! command -v node >/dev/null 2>&1 && ! command -v bun >/dev/null 2>&1; then
  missing+=(deno)
fi

if ((${#missing[@]})); then
  if [[ "$(uname)" == Darwin ]] && command -v brew >/dev/null 2>&1; then
    say "Cài ${missing[*]} bằng Homebrew…"
    brew install "${missing[@]}" || warn "Không cài được, hãy chạy: brew install ${missing[*]}"
  else
    warn "Còn thiếu: ${missing[*]} — hãy cài bằng trình quản lý gói của máy bạn."
    [[ "$(uname)" == Linux ]] && warn "Linux cần thêm PortAudio để phát âm thanh: sudo apt install libportaudio2"
  fi
fi

say "Xong! Mở terminal mới rồi gõ: ytd"
