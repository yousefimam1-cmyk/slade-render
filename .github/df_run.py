import sys, numpy as np, soundfile as sf, torch
from df.enhance import enhance, init_df
src, dst = sys.argv[1], sys.argv[2]
x, sr = sf.read(src, dtype="float32", always_2d=True); x = x.mean(1)
model, st, _ = init_df()                      # DeepFilterNet3 (default)
assert sr == st.sr(), f"expected {st.sr()} Hz, got {sr}"
CH, CTX = 60 * sr, 2 * sr                     # 60 s chunks with 2 s context each side (stateful model: no seams)
out = np.zeros_like(x)
for a in range(0, len(x), CH):
    lo, hi = max(0, a - CTX), min(len(x), a + CH + CTX)
    y = enhance(model, st, torch.from_numpy(x[lo:hi])[None], pad=True)[0].numpy()
    seg = y[a - lo: a - lo + min(CH, len(x) - a)]
    out[a: a + len(seg)] = seg
    print(f"{a // sr}s/{len(x) // sr}s", flush=True)
sf.write(dst, out, sr, format="FLAC")
