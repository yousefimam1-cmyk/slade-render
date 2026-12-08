#!/usr/bin/env python3
"""G30 thumbnail / reel cover (runs on the runner after the render; never prints text).

  g30_cover.py --id <id> --pkg <pkg> [--t SEC] --hook-yt "..." --hook-ig "..." [--key-yt WORD] [--key-ig WORD]

Writes <pkg>/reels/<id>.thumb_yt.jpg and <id>.cover_ig.jpg (both 1080x1920) and <id>.cover_ig_grid.jpg (1080x1350 centre preview).
Look: full-bleed frame from the render, 18 px orange #FF6A00 border, ONE hook (white, one orange key word, heavy black stroke)
inside the grid-safe centre (y 285-1635). Different hook per platform (playbook R10). No game name, no price, no face, no zoom/shake.
Frame choice: the sharpest, most colourful frame among candidates (never dark/blank); --t forces a time.
"""
import argparse, os, subprocess, sys, glob
W, H, BORDER = 1080, 1920, 18
ORANGE = (255, 106, 0); WHITE = (255, 255, 255); BLACK = (0, 0, 0)
SAFE_Y0, SAFE_Y1 = (H - 1350) // 2, (H + 1350) // 2          # 285..1635
FONT_DIRS = [os.environ.get("G30_FONTS", ""), "g30_fonts", "fonts", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "g30_fonts")]
FONT_PREF = ("Tajawal-Black", "Tajawal-ExtraBold", "Baloo", "Tajawal")

def find_font():
    for d in FONT_DIRS:
        if not d: continue
        fs = sorted(glob.glob(os.path.join(d, "**", "*.[to]tf"), recursive=True))
        for pref in FONT_PREF:
            for f in fs:
                if pref.lower() in os.path.basename(f).lower(): return f
        if fs: return fs[0]
    return None

def shape(s):
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(s))
    except Exception: return s

def duration(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p], capture_output=True)
    try: return float(r.stdout.decode().strip())
    except ValueError: return 0.0

def grab(mp4, t):
    import numpy as np
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", mp4, "-frames:v", "1", "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=120)
    a = np.frombuffer(r.stdout, np.uint8)
    return a.reshape(H, W, 3) if a.size == W * H * 3 else None

def score(a):
    """sharp + colourful + not dark: higher is a better cover frame"""
    import numpy as np
    g = a.astype(np.float32).mean(axis=2); sharp = float(np.abs(np.diff(g[::4, ::4], axis=1)).mean())
    sat = float((a.max(axis=2).astype(np.float32) - a.min(axis=2)).mean()); lum = float(g.mean())
    if lum < 40 or lum > 235: return 0.0
    return sharp + 0.5 * sat

def pick_frame(mp4, t=None):
    d = duration(mp4)
    cands = [t] if t is not None else [d * f for f in (0.12, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)] if d > 3 else [0.5]
    best = None
    for c in cands:
        a = grab(mp4, max(0.0, min(c, max(d - 0.1, 0))))
        if a is not None and (best is None or score(a) > best[0]): best = (score(a), a)
    return best[1] if best else None

def draw_hook(img, hook, key, font_path, y_center):
    from PIL import ImageDraw, ImageFont
    d = ImageDraw.Draw(img); words = hook.split(); key = (key or "").strip()
    size = 150
    while size > 70:
        f = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
        lines, cur = [], []
        for w in words:                                    # wrap to the safe box width 960
            t = shape(" ".join(cur + [w]))
            if cur and d.textlength(t, font=f) > 960: lines.append(cur); cur = [w]
            else: cur.append(w)
        if cur: lines.append(cur)
        if len(lines) <= 3 and all(d.textlength(shape(" ".join(l)), font=f) <= 960 for l in lines): break
        size -= 8
    lh = int(size * 1.35); y = y_center - lh * len(lines) // 2
    for l in lines:
        # RTL: first word on the right. Draw word by word right-to-left so the key word can be orange.
        ws = [(w, ORANGE if (key and w == key) else WHITE) for w in l]
        widths = [d.textlength(shape(w), font=f) for w, _ in ws]; sp = d.textlength(" ", font=f) or size * 0.3
        x = (W + (sum(widths) + sp * (len(ws) - 1))) / 2
        for (w, col), wd in zip(ws, widths):
            x -= wd
            d.text((x, y), shape(w), font=f, fill=col, stroke_width=max(8, size // 9), stroke_fill=BLACK)
            x -= sp
        y += lh

def make(frame, hook, key, out, font_path):
    import numpy as np
    from PIL import Image
    img = Image.fromarray(frame).convert("RGB")
    g = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]       # soft vignette top/bottom only (no zoom)
    a = np.asarray(img, np.float32) * (1 - 0.35 * (np.abs(g - 0.5) * 2) ** 2); img = Image.fromarray(a.astype(np.uint8))
    draw_hook(img, hook, key, font_path, (SAFE_Y0 + SAFE_Y1) // 2 - 80)
    from PIL import ImageDraw
    ImageDraw.Draw(img).rectangle([0, 0, W - 1, H - 1], outline=ORANGE, width=BORDER)
    img.save(out, quality=92); return img

def run(rid, pkg, t, hooks, font=None, mp4=None, outdir=None):
    """pkg layout (runner): <pkg>/reels/<id>.mp4. PC layout: pass mp4= and outdir= explicitly."""
    mp4 = mp4 or os.path.join(pkg, "reels", rid + ".mp4"); outdir = outdir or os.path.join(pkg, "reels"); fr = pick_frame(mp4, t)
    if fr is None: raise RuntimeError("no frame")
    fp = font or find_font(); outs = []
    for kind, name in (("yt", rid + ".thumb_yt.jpg"), ("ig", rid + ".cover_ig.jpg")):
        hook, key = hooks[kind]
        o = os.path.join(outdir, name); img = make(fr, hook, key, o, fp); outs.append(o)
        if kind == "ig":
            g = o.replace(".cover_ig.jpg", ".cover_ig_grid.jpg"); img.crop((0, SAFE_Y0, W, SAFE_Y1)).save(g, quality=90); outs.append(g)
    return outs

# ---- QA helpers (also used by the PC render: g30_render.cover_and_first_frame_qa) ----
FF_LUM_MIN = 45.0; FF_STD_MIN = 18.0; HOOK_WHITE_MIN = 0.015; HOOK_BLACK_MIN = 0.03; HOOK_BAND = (0.14, 0.30)

def first_frame_codes(mp4):
    import numpy as np
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", mp4, "-frames:v", "1", "-vf", "scale=270:480", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=60)
    a = np.frombuffer(r.stdout, np.uint8)
    if a.size != 480 * 270 * 3: return ["first_frame_missing"]
    a = a.reshape(480, 270, 3); g = a.astype(np.float32).mean(axis=2); out = []
    if g.mean() < FF_LUM_MIN or g.std() < FF_STD_MIN: out.append("first_frame_dark")
    gb = g[int(HOOK_BAND[0] * 480):int(HOOK_BAND[1] * 480)]
    if not ((gb > 235).mean() >= HOOK_WHITE_MIN and (gb < 25).mean() >= HOOK_BLACK_MIN): out.append("no_hook")
    return out

def thumb_codes(d, rid):
    from PIL import Image
    for n, size in ((rid + ".thumb_yt.jpg", (W, H)), (rid + ".cover_ig.jpg", (W, H)), (rid + ".cover_ig_grid.jpg", (W, 1350))):
        p = os.path.join(d, n)
        try:
            if os.path.getsize(p) < 5000 or Image.open(p).size != size: return ["no_thumb"]
        except Exception: return ["no_thumb"]
    return []

def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--id", required=True); ap.add_argument("--pkg", required=True); ap.add_argument("--t", type=float)
    ap.add_argument("--hooks-json", help='{"yt":["hook","key"],"ig":["hook","key"]} written by farm_g30 next to the reel')
    for k in ("yt", "ig"): ap.add_argument(f"--hook-{k}"); ap.add_argument(f"--key-{k}", default="")
    a = ap.parse_args(argv)
    if a.hooks_json:
        import json
        try:
            h = json.load(open(a.hooks_json, encoding="utf-8")); a.hook_yt, a.key_yt = (h["yt"] + [""])[:2]; a.hook_ig, a.key_ig = (h["ig"] + [""])[:2]
        except Exception: print(f"COVER FAIL {a.id} hooks"); return 0
    if not (a.hook_yt and a.hook_ig): print(f"COVER FAIL {a.id} hooks"); return 0
    try: run(a.id, a.pkg, a.t, {"yt": (a.hook_yt, a.key_yt), "ig": (a.hook_ig, a.key_ig)}); print(f"COVER OK {a.id}")
    except Exception as e: print(f"COVER FAIL {a.id} {type(e).__name__}"); return 0     # QA then reports no_thumb
    return 0

if __name__ == "__main__":
    sys.exit(main())
