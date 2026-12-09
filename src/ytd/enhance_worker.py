"""Chạy FlashSR (bandwidth extension / upscale) — file này chạy trong môi trường PyTorch riêng
(~/.local/share/ytd/flashsr-env), KHÔNG import gì từ gói ytd.

    python enhance_worker.py <flashsr_src> <weights_dir> <in.npy> <out.npy> <cutoff_hz|auto>

in/out: float32 [kênh, mẫu] @ 48 kHz. In ra stdout các dòng "PROGRESS i n" và "DEVICE x".
"""

import os
import sys

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")  # op nào MPS chưa hỗ trợ thì chạy CPU

import numpy as np  # noqa: E402
import torch  # noqa: E402

FRAME = 245_760  # model chỉ nhận đúng 5.12 s @ 48 kHz
OVERLAP = 24_000  # 0.5 s chồng lấn giữa các đoạn → crossfade để không có vết nối
SR = 48_000
FOLD_MIN = 65_536  # conv1d dài hơn ngưỡng này thì cắt khúc (xem patch_fast_ops)
FOLD_SEG = 8_192

# Kernel Metal gộp Activation1d của BigVGAN (upsample x2 → snake → lowpass + downsample x2) làm một
# lượt: bản gốc gọi 3 op riêng (2 cái là depthwise conv rất chậm trên MPS), ~90 lần mỗi đoạn.
# Kết quả khớp bản gốc tới sai số float32 (~1e-6), nhanh hơn ~7 lần.
ACT_SHADER = r"""
#include <metal_stdlib>
using namespace metal;
kernel void act1d(device float* y [[buffer(0)]], device const float* x [[buffer(1)]],
                  device const float* f [[buffer(2)]], device const float* g [[buffer(3)]],
                  device const float* a [[buffer(4)]], device const float* ib [[buffer(5)]],
                  constant int& L [[buffer(6)]], constant int& C [[buffer(7)]],
                  uint id [[thread_position_in_grid]]) {
    int row = id / L, t = id % L, c = row % C;
    device const float* xr = x + (long)row * L;
    float al = a[c], b = ib[c], acc = 0.0f;
    int L2 = 2 * L;
    for (int k = 0; k < 12; k++) {              // lowpass 12 tap, pad replicate (5, 6), stride 2
        int n = clamp(2 * t + k - 5, 0, L2 - 1);
        int i0 = (n + 5) / 2;                     // upsample: conv_transpose 12 tap, stride 2
        float u = 0.0f;
        for (int i = i0; i < i0 + 6; i++)
            u += f[n + 15 - 2 * i] * xr[clamp(i - 5, 0, L - 1)];
        u *= 2.0f;
        float s = sin(u * al);
        acc += g[k] * (u + b * s * s);            // snake / snakebeta
    }
    y[id] = acc;
}
"""


def patch_fast_ops() -> None:
    """Thay các op chậm trong vocoder bằng bản tương đương (cùng kết quả), không sửa code gốc."""
    import torch.nn.functional as F
    from FlashSR.BigVGAN.activations import SnakeBeta
    from FlashSR.BigVGAN.alias_free_torch.act import Activation1d
    from FlashSR.BigVGAN.alias_free_torch.resample import UpSample1d

    def up_polyphase(self, x):  # conv_transpose depthwise → 1 conv1d polyphase, khớp tuyệt đối
        B, C, _ = x.shape
        s, K = self.stride, self.kernel_size
        x = F.pad(x, (self.pad, self.pad), mode="replicate").reshape(B * C, 1, -1)
        w = self.filter.reshape(K // s, s).flip(0).t().unsqueeze(1) * self.ratio
        y = F.conv1d(x, w, padding=K // s - 1).transpose(1, 2).reshape(B, C, -1)
        return y[..., self.pad_left:-self.pad_right]

    UpSample1d.forward = up_polyphase

    # conv1d trên MPS rất chậm khi chuỗi dài (L ≥ ~100k mẫu, ít kênh): cắt chuỗi thành các khúc
    # 8192 mẫu (kèm phần chồng biên) xếp vào batch → cùng phép tính, nhanh hơn 3–5 lần
    real_conv = torch.nn.Conv1d._conv_forward

    def folded_conv(self, x, weight, bias):
        if (x.device.type != "mps" or x.dim() != 3 or x.shape[-1] <= FOLD_MIN or self.stride != (1,)
                or self.groups != 1 or self.padding_mode != "zeros" or isinstance(self.padding, str)):
            return real_conv(self, x, weight, bias)
        B, _, L = x.shape
        p, d = self.padding[0], self.dilation[0]
        halo = d * (weight.shape[-1] - 1)
        lout = L + 2 * p - halo
        n = -(-lout // FOLD_SEG)
        xs = F.pad(x, (p, p + n * FOLD_SEG - lout)).unfold(2, FOLD_SEG + halo, FOLD_SEG)
        xs = xs.permute(0, 2, 1, 3).reshape(B * n, -1, FOLD_SEG + halo)
        y = F.conv1d(xs, weight, bias, dilation=d)
        return y.reshape(B, n, -1, FOLD_SEG).permute(0, 2, 1, 3).reshape(B, -1, n * FOLD_SEG)[..., :lout]

    torch.nn.Conv1d._conv_forward = folded_conv

    if not (torch.backends.mps.is_available() and hasattr(torch.mps, "compile_shader")):
        return
    try:
        lib = torch.mps.compile_shader(ACT_SHADER)
    except Exception:
        return
    orig = Activation1d.forward

    def fused(self, x):
        up, down = self.upsample, self.downsample.lowpass
        if (x.device.type != "mps" or up.ratio != 2 or up.kernel_size != 12
                or down.kernel_size != 12 or down.stride != 2 or not hasattr(self.act, "alpha")):
            return orig(self, x)
        act = self.act
        alpha = act.alpha.exp() if act.alpha_logscale else act.alpha
        if isinstance(act, SnakeBeta):
            beta = act.beta.exp() if act.alpha_logscale else act.beta
        else:  # Snake: x + 1/alpha * sin²(alpha·x)
            beta = alpha
        ib = 1.0 / (beta + act.no_div_by_zero)
        B, C, L = x.shape
        dtype = x.dtype
        x = x.float().contiguous()
        y = torch.empty_like(x)
        lib.act1d(y, x, up.filter.float().reshape(-1).contiguous(), down.filter.float().reshape(-1).contiguous(),
                  alpha.float().contiguous(), ib.float().contiguous(), L, C, threads=B * C * L)
        return y.to(dtype)

    Activation1d.forward = fused


def load_model(src: str, weights: str, device: torch.device):
    sys.path.insert(0, src)
    real_load = torch.load
    # checkpoint lưu từ máy CUDA → ép load về CPU; file .pth cũ cần weights_only=False
    torch.load = lambda *a, **k: real_load(*a, **{"map_location": "cpu", "weights_only": False, **k})
    try:
        from FlashSR.FlashSR import FlashSR
        model = FlashSR(f"{weights}/student_ldm.pth", f"{weights}/sr_vocoder.pth", f"{weights}/vae.pth")
    finally:
        torch.load = real_load
    if not os.environ.get("YTD_NO_FAST"):
        patch_fast_ops()
    return model.eval().to(device)


def run(model, x: np.ndarray, cutoff: float | None, device: torch.device) -> np.ndarray:
    ch, n = x.shape
    hop = FRAME - OVERLAP
    starts = list(range(0, max(n - OVERLAP, 1), hop))
    out = np.zeros_like(x)
    wsum = np.zeros(n, dtype=np.float32)
    ramp = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, OVERLAP))).astype(np.float32)
    for i, s in enumerate(starts):
        seg = x[:, s:s + FRAME]
        length = seg.shape[1]
        w = np.ones(length, dtype=np.float32)
        if i > 0:
            w[:OVERLAP] = ramp[:length] if length < OVERLAP else ramp
        if i < len(starts) - 1:
            w[-OVERLAP:] = ramp[::-1]
        if np.abs(seg).max() < 1e-5:  # đoạn im lặng: model chuẩn hoá theo biên độ → chia 0
            y = np.zeros_like(seg)
        else:
            pad = np.zeros((ch, FRAME), dtype=np.float32)
            pad[:, :length] = seg
            with torch.no_grad():
                pred = model(torch.from_numpy(pad).to(device), lowpass_input=True,
                             lowpass_cutoff_freq=cutoff)
            y = np.nan_to_num(pred.float().cpu().numpy()[:, :length])
        out[:, s:s + length] += y * w
        wsum[s:s + length] += w
        print(f"PROGRESS {i + 1} {len(starts)}", flush=True)
    return out / np.maximum(wsum, 1e-6)


def main() -> None:
    src, weights, inp, outp, cutoff = sys.argv[1:6]
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    if os.environ.get("YTD_DEVICE"):
        device = torch.device(os.environ["YTD_DEVICE"])
    print(f"DEVICE {device}", flush=True)
    model = load_model(src, weights, device)
    x = np.load(inp).astype(np.float32)
    y = run(model, x, None if cutoff == "auto" else float(cutoff), device)
    np.save(outp, y.astype(np.float32))


if __name__ == "__main__":
    main()
