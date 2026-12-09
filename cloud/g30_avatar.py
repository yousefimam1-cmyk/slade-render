#!/usr/bin/env python3
"""G30: put the Slade 3D VTuber (slade3d/) on a finished episode, lower-left, lip-synced to the episode voiceover.

  g30_avatar.py --mp4 EP.mp4 --vo vo.wav --script script.json --qa qa.json --work DIR [--out OUT.mp4] [--no-avatar]
               [--py PYTHON_WITH_BPY] [--res 640] [--samples 1] [--twos 0.35] [--report EP.avatar.json]

- Roles: script.json "lines"[i].role, timed by qa.json "captions" (first caption of line i). The voiceover is time-stretched by
  qa.json voice.tempo (the episode audio is the sped-up VO), so the mouth follows the episode audio.
- Poses toward the gameplay (he stands lower-left): what -> point_right, places -> point_up, funny -> present, punch -> hype,
  cta -> finger_point_cam, others idle. Body turned 12 deg toward the centre.
- Render: EEVEE, transparent, 1134 x 1134 (2x the 567 px display square, lanczos down = supersampled AA), 2 samples, only the
  figure region (--border), body on 2s with in-betweens re-rendered when the mouth changes (animate.py --twos).
- Composite: avatar square scaled to SQ px (figure ~420 px tall), left edge against the 18 px border (x ~24), torso bottom y ~1298, soft dark halo + drop shadow +
  3 px dark outline, hidden on frame 0, pops in (easeOutBack) at POP_S. The original audio is copied untouched.
- Report (QA input): pop_in_s, first_visible_frame, union bbox of the opaque avatar over all frames, per-pose boxes, render_s.
--no-avatar: copies nothing, writes a report with status "skipped" and exits 0.
"""
import argparse, glob, json, math, os, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SLADE = os.path.join(os.path.dirname(HERE), "slade3d")
FPS = 30
# placement on 1080x1920 (v5): figure ~420 px tall, lower-left inside the cross-platform safe zone (x 90-990, y 260-1660)
SQ = 567                  # rendered square scaled to SQ x SQ (figure fills ~74 % of the square)
X0, Y0 = -123, 768         # top-left of the avatar square: figure hugs the 18 px orange border (left edge ~x 24), torso bottom y ~1298
PAD = 60
POP_S = 0.6
ROLE_POSE = dict(what="point_right", places="point_up", funny="present", punch="hype", cta="finger_point_cam")


def run(cmd, **k):
    return subprocess.run(cmd, check=True, **k)

def ffprobe_frames(mp4):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets",
                        "-of", "csv=p=0", mp4], capture_output=True, text=True)
    return int(r.stdout.strip() or 0)

def tracks(script, qa):
    lines = script.get("lines") or []
    caps = qa.get("captions") or []
    start = {}
    for c in caps:
        i = int(c.get("line", -1))
        if i >= 0 and i not in start: start[i] = float(c.get("t0", 0.0))
    expr, pose = [], []
    for i, ln in enumerate(lines):
        if i not in start: continue
        role = str(ln.get("role", "")).strip().lower()
        expr.append(dict(t=round(start[i], 3), expr=role))
        pose.append(dict(t=round(max(0.0, start[i] - 0.15), 3), pose=ROLE_POSE.get(role, "idle")))
    if not expr: expr, pose = [dict(t=0.0, expr="hook")], [dict(t=0.0, pose="idle")]
    return expr, pose

def back(x, c=0.8):
    x = min(max(x, 0.0), 1.0); return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2

SAFE_X0, MAX_Y1 = 24, 1298   # clamp: a pose swing that would cross these is nudged back for those frames (eased, no pop)

def _scaled(frames, f):
    from PIL import Image
    t = f / FPS
    if t < POP_S or not frames: return None
    k = back((t - POP_S) / 0.25)
    av = Image.open(frames[min(f, len(frames) - 1)]).convert("RGBA")
    sz = max(2, int(SQ * k)); av = av.resize((sz, sz), Image.LANCZOS)
    return av, PAD + (SQ - sz) // 2, PAD + int(SQ * 0.92) - int(sz * 0.92)

def clamp_offsets(raw, n):
    """per-frame (dx, dy) that keep the figure inside x >= SAFE_X0 and y <= MAX_Y1, widened +-6 frames and eased"""
    import numpy as np
    dx = np.zeros(n); dy = np.zeros(n)
    for f, b in enumerate(raw):
        if b: dx[f] = max(0, SAFE_X0 - b[0]); dy[f] = min(0, MAX_Y1 - b[3])
    def widen(a, fn):
        return np.array([fn(a[max(0, i - 6):i + 7]) for i in range(n)])
    k = np.array([1, 2, 3, 4, 3, 2, 1], float); k /= k.sum()
    dx = np.maximum(np.convolve(widen(dx, np.max), k, "same"), dx)
    dy = np.minimum(np.convolve(widen(dy, np.min), k, "same"), dy)
    return np.ceil(dx).astype(int), np.floor(dy).astype(int)

def overlay_frames(frames, n, odir):
    """PNG sequence of PAD-padded canvases (avatar + halo + shadow + outline); returns per-frame figure bbox in 1080x1920 coords"""
    from PIL import Image, ImageFilter
    os.makedirs(odir, exist_ok=True)
    CW = SQ + 2 * PAD
    raw = []
    for f in range(n):                                   # pass 1: where would the figure be
        s = _scaled(frames, f)
        if not s: raw.append(None); continue
        av, ax, ay = s; bb = av.split()[3].point(lambda v: 255 if v > 96 else 0).getbbox()
        raw.append(None if bb is None else [bb[0] + ax + X0 - PAD, bb[1] + ay + Y0 - PAD, bb[2] + ax + X0 - PAD, bb[3] + ay + Y0 - PAD])
    DX, DY = clamp_offsets(raw, n)
    empty = Image.new("RGBA", (CW, CW), (0, 0, 0, 0))
    boxes = []
    for f in range(n):                                   # pass 2: draw
        out = os.path.join(odir, "o_%05d.png" % f); s = _scaled(frames, f)
        if not s:
            empty.save(out); boxes.append(None); continue
        av, ax, ay = s; ax += int(DX[f]); ay += int(DY[f])
        al = av.split()[3]
        can = Image.new("RGBA", (CW, CW), (0, 0, 0, 0))
        halo = Image.new("L", (CW, CW), 0); halo.paste(al, (ax, ay))
        halo = halo.filter(ImageFilter.GaussianBlur(11)).point(lambda v: int(min(255, v * 1.4) * 0.60))
        can.alpha_composite(Image.merge("RGBA", (Image.new("L", (CW, CW), 8),) * 3 + (halo,)))
        sh = Image.new("L", (CW, CW), 0); sh.paste(al.point(lambda v: int(v * 0.55)), (ax + 6, ay + 8)); sh = sh.filter(ImageFilter.GaussianBlur(6))
        can.alpha_composite(Image.merge("RGBA", (Image.new("L", (CW, CW), 0),) * 3 + (sh,)))
        ol = Image.new("L", (CW, CW), 0); ol.paste(al.point(lambda v: 255 if v > 40 else 0), (ax, ay))
        ol = ol.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(0.8))
        can.alpha_composite(Image.merge("RGBA", (Image.new("L", (CW, CW), 11), Image.new("L", (CW, CW), 10), Image.new("L", (CW, CW), 14), ol)))
        can.alpha_composite(av, (ax, ay))
        can.save(out, compress_level=1)
        bb = al.point(lambda v: 255 if v > 96 else 0).getbbox()      # the figure itself (halo/shadow are soft and excluded)
        boxes.append(None if bb is None else [bb[0] + ax + X0 - PAD, bb[1] + ay + Y0 - PAD, bb[2] + ax + X0 - PAD, bb[3] + ay + Y0 - PAD])
    return boxes

def union(bs):
    bs = [b for b in bs if b]
    if not bs: return None
    return [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)]

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mp4", required=True); ap.add_argument("--vo"); ap.add_argument("--script"); ap.add_argument("--qa")
    ap.add_argument("--work", required=True); ap.add_argument("--out"); ap.add_argument("--report")
    ap.add_argument("--no-avatar", action="store_true"); ap.add_argument("--py", default=os.environ.get("SLADE_PY", sys.executable))
    ap.add_argument("--res", type=int, default=1134); ap.add_argument("--samples", type=int, default=2); ap.add_argument("--twos", type=float, default=0.35)
    ap.add_argument("--border", default="0.15,0.05,0.99,0.97", help="render region (fractions, y from the bottom); '' = whole frame")
    ap.add_argument("--blend", default=os.path.join(SLADE, "slade.blend")); ap.add_argument("--limit", type=int, help="test: render only N frames")
    ap.add_argument("--preset", default=os.environ.get("RF_PRESET", "slow")); ap.add_argument("--crf", default=os.environ.get("RF_CRF", "22"))
    a = ap.parse_args(argv)
    out = a.out or a.mp4
    report = a.report or os.path.splitext(out)[0] + ".avatar.json"
    rep = dict(status="skipped", version="v5", pop_in_s=POP_S, square=[X0, Y0, SQ])
    if a.no_avatar:
        if out != a.mp4: shutil.copyfile(a.mp4, out)
        json.dump(rep, open(report, "w"), indent=1); print("AVATAR SKIP reason=flag"); return 0
    t0 = time.time(); os.makedirs(a.work, exist_ok=True)
    script = json.load(open(a.script, encoding="utf-8")); qa = json.load(open(a.qa, encoding="utf-8"))
    tempo = float((qa.get("voice") or {}).get("tempo") or 1.0)
    vo = os.path.join(a.work, "vo_t.wav")
    flt = [] if abs(tempo - 1.0) < 1e-3 else ["-filter:a", f"atempo={tempo:.4f}"]
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", a.vo, *flt, "-ar", "24000", "-ac", "1", vo])
    expr, pose = tracks(script, qa)
    json.dump(expr, open(os.path.join(a.work, "expr.json"), "w")); json.dump(pose, open(os.path.join(a.work, "pose.json"), "w"))
    fr = os.path.join(a.work, "frames"); shutil.rmtree(fr, ignore_errors=True)
    cmd = [a.py, os.path.join(SLADE, "animate.py"), "--wav", vo, "--expr", os.path.join(a.work, "expr.json"),
           "--pose", os.path.join(a.work, "pose.json"), "--poses", os.path.join(SLADE, "poses.json"), "--seed", "5", "--side", "1.0",
           "--turn", "12", "--blend", a.blend, "--out", fr, "--engine", "eevee", "--samples", str(a.samples), "--res", str(a.res)]
    if a.twos: cmd += ["--twos", str(a.twos)]
    if a.border: cmd += ["--border", a.border]
    if a.limit: cmd += ["--limit", str(a.limit)]
    with open(os.path.join(a.work, "animate.log"), "w") as lg: run(cmd, stdout=lg, stderr=subprocess.STDOUT)
    t_render = time.time() - t0
    frames = sorted(glob.glob(os.path.join(fr, "f_*.png")))
    n = ffprobe_frames(a.mp4)
    od = os.path.join(a.work, "ov")
    boxes = overlay_frames(frames, n, od)
    tmp_out = os.path.join(a.work, "with_avatar.mp4")
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", a.mp4, "-framerate", str(FPS), "-i", os.path.join(od, "o_%05d.png"),
         "-filter_complex", f"[0:v][1:v]overlay={X0 - PAD}:{Y0 - PAD}:eof_action=pass,format=yuv420p[v]",
         "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", a.preset, "-crf", str(a.crf), "-c:a", "copy",
         "-movflags", "+faststart", tmp_out])
    shutil.move(tmp_out, out)
    first = next((i for i, b in enumerate(boxes) if b), None)
    per_pose = {}
    for p_i, p in enumerate(pose):
        f0 = int(p["t"] * FPS) + 8; f1 = int(pose[p_i + 1]["t"] * FPS) if p_i + 1 < len(pose) else n
        u = union(boxes[f0:max(f0 + 1, f1)])
        if u: per_pose.setdefault(p["pose"], []).append(u)
    vis = [(i, b) for i, b in enumerate(boxes) if b]
    ext = {k: (max if k in ("x1", "y1") else min)(vis, key=lambda ib: ib[1][j])[0] for j, k in enumerate(("x0", "y0", "x1", "y1"))} if vis else {}
    rep.update(extreme_frames=ext)
    rep.update(status="ok", first_visible_frame=first, frames=n, rendered=len(frames), bbox=union(boxes),
               pose_bbox={k: union(v) for k, v in per_pose.items()}, render_s=round(t_render, 1), total_s=round(time.time() - t0, 1),
               res=a.res, samples=a.samples, twos=a.twos)
    json.dump(rep, open(report, "w"), indent=1)
    print(f"AVATAR OK frames={n} secs={int(rep['total_s'])}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
