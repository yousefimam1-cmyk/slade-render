#!/usr/bin/env python3
"""Slade 3D VTuber animation + render pipeline (headless bpy, Blender 4.x/5.x).

  python animate.py --wav vo.wav [--expr track.json] [--seed 7] [--out frames_dir]
                    [--fmt png|webm|prores] [--blend slade.blend] [--rhubarb]

Pipeline: wav -> per-frame curves (pure numpy, deterministic per seed) -> keyframes on
the rig (shape keys + pose bones) -> EEVEE RGBA render (1080x1080, 30 fps, transparent).
Expression track JSON: [{"t": 0.0, "expr": "shock"}, ...]; roles map via ROLE_EXPR.
Rig axes (upright bones): yaw=local Y, pitch=local X, roll=local Z. Change AXES if the real
model differs.
"""
import argparse, json, math, os, shutil, subprocess, sys, time
import numpy as np

FPS, RES = 30, 1080
AXES = dict(yaw=1, pitch=0, roll=2)          # euler index per motion
ROLE_EXPR = dict(hook="shock", what="neutral", places="neutral", funny="happy", coop="happy",
                 trend="smug", punch="hype", cta="smug")
# arm/sword pose per G30 role (v3). "point_side" -> point_left/right toward the gameplay (--game-side)
ROLE_POSE = dict(what="point_side", places="point_side", funny="present", punch="hype", cta="finger_point_cam")
POSE_T = 7            # transition frames (6-8)
POSE_BACK = 1.15      # easeOutBack overshoot constant (~5-6 % follow-through)
MOUTHS = ["mouth_A", "mouth_B", "mouth_C", "mouth_D", "mouth_E"]   # rest, small, wide, round, teeth
CTRL = ["blink_L", "blink_R", "eyes_wide", "eyes_happy", "eyes_half", "brow_up_L", "brow_up_R",
        "brow_down_L", "brow_down_R", "brow_angry", "brow_sad"]
# expression -> target shape weights, head offset (yaw,pitch,roll deg), mouth-open gain, motion gain
EXPR = {
 "neutral": dict(w={}, head=(0, 0, 0), mg=1.0, mo=1.0),
 "happy":   dict(w=dict(eyes_happy=.8, brow_up_L=.25, brow_up_R=.25), head=(0, 1.5, 2), mg=1.05, mo=1.1),
 "hype":    dict(w=dict(eyes_wide=.55, brow_up_L=.7, brow_up_R=.7), head=(0, -2, 0), mg=1.2, mo=1.5),
 "shock":   dict(w=dict(eyes_wide=1., brow_up_L=.9, brow_up_R=.9), head=(0, -3.5, 0), mg=1.1, mo=1.2),
 "smug":    dict(w=dict(eyes_half=.55, brow_up_L=.35, brow_down_R=.25), head=(2.5, 1, -3), mg=.95, mo=.8),
 "sad":     dict(w=dict(brow_sad=.9, eyes_half=.25), head=(0, 4, 2), mg=.8, mo=.6),
 "angry":   dict(w=dict(brow_angry=.9, brow_down_L=.5, brow_down_R=.5, eyes_half=.2), head=(0, 2, 0), mg=1.1, mo=1.1),
}

# ---------------------------------------------------------------- helpers
def smoothstep(x): x = np.clip(x, 0, 1); return x * x * (3 - 2 * x)

def make_noise(rng, n_frames, period_s, octaves=2):
    """Smooth 1-D value noise in [-1,1], cubic interpolated (no jitter)."""
    out = np.zeros(n_frames)
    for o in range(octaves):
        step = max(2.0, period_s * FPS / (2 ** o))
        knots = rng.uniform(-1, 1, int(n_frames / step) + 4)
        x = np.arange(n_frames) / step
        i = x.astype(int); f = smoothstep(x - i)
        out += (knots[i] * (1 - f) + knots[i + 1] * f) / (2 ** o)
    return out / (2 - 2 ** (1 - octaves))

def lowpass(x, a):                     # one-pole, a in (0,1], 1 = none
    y = np.empty_like(x, dtype=float); s = x[0]
    for i, v in enumerate(x): s += a * (v - s); y[i] = s
    return y

def smooth3(x):                        # ~2 frame smoothing (1-2-1 kernel, edge padded)
    p = np.pad(x, ((1, 1),) + ((0, 0),) * (x.ndim - 1), mode="edge")
    return 0.25 * p[:-2] + 0.5 * p[1:-1] + 0.25 * p[2:]

def impulse_train(n, peaks, strengths, tau, freq=0.0):
    """Damped response (optionally oscillating) at given frame peaks."""
    out = np.zeros(n)
    for p, s in zip(peaks, strengths):
        k = np.arange(n - p)
        out[p:] += s * np.exp(-k / tau) * (np.cos(2 * math.pi * freq * k / FPS) if freq else 1)
    return out

# ---------------------------------------------------------------- audio
def load_wav(path):
    from scipy.io import wavfile
    sr, d = wavfile.read(path)
    d = d.astype(np.float64)
    if d.ndim > 1: d = d.mean(1)
    if d.dtype.kind in "iu" or np.abs(d).max() > 1.5: d /= max(1.0, np.abs(d).max())
    return sr, d

def audio_features(sr, y, n_frames):
    """Per-frame RMS (0..1 normalised, log-ish) and spectral centroid (Hz)."""
    hop = sr / FPS; win = int(sr * 0.04)
    rms = np.zeros(n_frames); cen = np.zeros(n_frames)
    w = np.hanning(win)
    for f in range(n_frames):
        c = int((f + 0.5) * hop); a = max(0, c - win // 2); seg = y[a:a + win]
        if len(seg) < win: seg = np.pad(seg, (0, win - len(seg)))
        r = math.sqrt(np.mean(seg ** 2)); rms[f] = r
        sp = np.abs(np.fft.rfft(seg * w)); fr = np.fft.rfftfreq(win, 1 / sr)
        cen[f] = (sp * fr).sum() / sp.sum() if sp.sum() > 1e-9 else 0
    db = 20 * np.log10(rms + 1e-6)
    ref = np.percentile(db, 98)
    norm = np.clip((db - (ref - 40)) / 40, 0, 1)          # 40 dB window under the loud peak
    return norm, cen

def rhubarb_visemes(wav, n_frames):
    exe = shutil.which("rhubarb")
    if not exe: return None
    out = subprocess.run([exe, "-f", "json", "-q", wav], capture_output=True, text=True)
    if out.returncode: return None
    m = dict(X=0, A=0, B=4, C=2, D=2, E=3, F=3, G=4, H=1)
    oh = np.zeros((n_frames, 5))
    for cue in json.loads(out.stdout)["mouthCues"]:
        a, b = int(cue["start"] * FPS), int(math.ceil(cue["end"] * FPS))
        oh[a:min(b, n_frames), m[cue["value"]]] = 1
    return oh

# ---------------------------------------------------------------- expression track
def build_expr_weights(track, n):
    """Per-frame blend of expression presets, each change eased over 5 frames."""
    names = list(EXPR)
    ev = sorted(((float(e["t"]), (lambda r: r if r in EXPR else "neutral")(ROLE_EXPR.get(e["expr"], e["expr"]))) for e in (track or [])), key=lambda e: e[0])
    if not ev or ev[0][0] > 0: ev.insert(0, (0.0, "neutral"))
    W = np.zeros((n, len(names))); cur = None; prev_idx = names.index(ev[0][1]); changes = []
    for f in range(n):
        t = f / FPS
        k = max(i for i, e in enumerate(ev) if e[0] <= t + 1e-9)
        W[f, names.index(ev[k][1])] = 1
    # ease: moving average over 5 frames via cumulative ramps
    ramp = np.ones(5) / 5
    Wp = np.pad(W, ((4, 0), (0, 0)), mode="edge")
    E = np.stack([np.convolve(Wp[:, j], ramp, mode="valid") for j in range(W.shape[1])], 1)
    E = smoothstep(E) * 0 + E   # linear box ease (4-6 frames), smoothed again below
    E = smooth3(E)
    E /= E.sum(1, keepdims=True)
    changes = [int(round(e[0] * FPS)) for e in ev[1:] if 0 <= e[0] * FPS < n]
    return names, E, changes

# ---------------------------------------------------------------- the solver
def solve(wav, track=None, seed=1, rhubarb=False, side=1.0):
    """Returns dict: n, shape{name:arr}, bone{name:(n,3) radians}, meta."""
    rng = np.random.default_rng(seed)
    sr, y = load_wav(wav)
    n = int(math.ceil(len(y) / sr * FPS))
    rms_raw, cen = audio_features(sr, y, n)
    rms = smooth3(rms_raw[:, None])[:, 0]
    env = lowpass(rms, 0.35)                                  # sentence-level energy
    phrase = lowpass(rms, 0.04)                               # ~0.8 s phrase energy
    active = smoothstep((phrase - 0.12) / 0.25)               # 0 on pauses, 1 while talking
    names, E, changes = build_expr_weights(track, n)
    ex = lambda key: sum(E[:, i] * (EXPR[nm][key] if np.isscalar(EXPR[nm][key]) else 0) for i, nm in enumerate(names))
    mouth_gain = ex("mo"); motion_gain = ex("mg")
    head_off = np.stack([sum(E[:, i] * EXPR[nm]["head"][k] for i, nm in enumerate(names)) for k in range(3)], 1)

    # ---- peaks (stressed syllables) via onset of envelope
    d = np.diff(rms, prepend=rms[0])
    thr = max(0.06, np.percentile(d[d > 0], 80) if (d > 0).any() else .06)
    peaks, strengths, onsets, last = [], [], [], -9
    for f in range(1, n - 1):
        if d[f] > thr and rms[f] >= rms[f - 1] and f - last >= 6 and rms[f] > 0.3:
            # take the local max in the next 3 frames
            g = f + int(np.argmax(rms[f:f + 3])); peaks.append(g); strengths.append(float(rms[g])); onsets.append(float(d[f])); last = f
    # ---- hype spikes
    spikes = [p for p, s, o_ in zip(peaks, strengths, onsets) if s > 0.9 and o_ >= thr]

    # ---- lip sync: RMS -> openness, centroid -> viseme mix, A on silence
    o = smoothstep((rms - 0.12) / 0.6) * mouth_gain
    o = np.clip(o, 0, 1)
    cn = lowpass(cen, 0.5)
    wE = smoothstep((cn - 2200) / 1800)                      # high centroid: teeth (s, f, t)
    wD = smoothstep((900 - cn) / 600) * (1 - wE)             # low centroid: round (o, u)
    wB = smoothstep((0.38 - o) / 0.3) * (1 - wE) * (1 - wD)  # small openings
    wC = np.clip(1 - wE - wD - wB, 0, 1)                     # wide
    mix = np.stack([np.zeros(n), wB, wC, wD, wE], 1)
    mix /= np.maximum(mix.sum(1, keepdims=True), 1e-6)
    if rhubarb:
        rv = rhubarb_visemes(wav, n)
        if rv is not None: mix = 0.5 * mix + 0.5 * smooth3(smooth3(rv)) ; mix /= np.maximum(mix.sum(1, keepdims=True), 1e-6)
    V = mix * (o[:, None] * 0.95)
    V[:, 0] = 1 - V[:, 1:].sum(1)                            # mouth_A takes the rest (silence = rest)
    V = smooth3(V)                                           # 2-frame smoothing
    V = np.clip(V, 0, 1); V /= V.sum(1, keepdims=True)
    shape = {m: V[:, i] for i, m in enumerate(MOUTHS)}

    # ---- head: smooth-noise drift scaled by phrase energy, nods, lean, settle
    N = lambda per: make_noise(rng, n, per)
    amp = (0.35 + 0.65 * active) * motion_gain               # settles on pauses
    yaw = 12 * 0.8 * N(2.6) * amp + side * 3.5 * (0.5 + 0.5 * active)   # gameplay-side drift
    pitch = 6 * 0.8 * N(2.1) * amp
    roll = 2.5 * N(3.3) * amp
    nod = impulse_train(n, peaks, [1.0 + s for s in strengths], 5.0, freq=1.6) * 2.4   # stressed-syllable nods
    pitch += lowpass(nod, 0.4)
    lean = 2.2 * lowpass(np.clip(env - 0.45, 0, 1) / 0.55, 0.12)     # lean forward into loud words
    yaw = np.clip(yaw + head_off[:, 0], -12 - 4, 12 + 4); pitch = np.clip(pitch + head_off[:, 1] + lean, -9, 9)
    roll += head_off[:, 2]
    # ---- spine breathing + lean (shoulders follow through spine)
    breath_ph = rng.uniform(0, 2 * math.pi); t = np.arange(n) / FPS
    breath = np.sin(2 * math.pi * 0.27 * t + breath_ph) * (1 + 0.5 * (1 - active))
    spine_pitch = 0.7 * breath + 1.8 * lean / 2.2 + 0.4 * N(4.0)
    spine_roll = 0.8 * N(3.0) * amp
    spine_yaw = 0.35 * yaw
    # ---- eyes: saccades, hold on camera while head turns
    sac = np.zeros((n, 2)); f = int(rng.uniform(10, 40)); cur = np.zeros(2)
    tgt = np.zeros((n, 2))
    nxt = f
    cur_t = np.zeros(2)
    for i in range(n):
        if i >= nxt:
            cur_t = np.array([rng.uniform(-3.5, 3.5), rng.uniform(-2, 2)]) * (0.4 if rng.random() < .4 else 1.0)
            nxt = i + int(rng.uniform(1, 3) * FPS)
        tgt[i] = cur_t
    # 3-frame ease into each saccade
    sac = lowpass(tgt, 0.55) if tgt.ndim == 1 else np.stack([lowpass(tgt[:, 0], 0.5), lowpass(tgt[:, 1], 0.5)], 1)
    head_total_yaw = yaw; head_total_pitch = pitch
    eye_yaw = -0.85 * (head_total_yaw - yaw.mean()) + sac[:, 0]       # counter-rotate: stays on camera
    eye_pitch = -0.85 * (head_total_pitch - pitch.mean()) + sac[:, 1]
    eye_yaw = np.clip(eye_yaw, -25, 25); eye_pitch = np.clip(eye_pitch, -18, 18)
    eye_yaw = smooth3(eye_yaw[:, None])[:, 0]; eye_pitch = smooth3(eye_pitch[:, None])[:, 0]

    # ---- blinks
    blink = np.zeros(n)
    prof = np.array([.45, 1.0, .85, .35, .1])
    def add_blink(f0):
        for k, v in enumerate(prof):
            if 0 <= f0 + k < n: blink[f0 + k] = max(blink[f0 + k], v)
    tb = int(rng.uniform(.5, 2.0) * FPS)
    while tb < n:
        add_blink(tb)
        if rng.random() < 0.18: add_blink(tb + 7)             # double blink
        tb += int(rng.uniform(2.0, 5.0) * FPS)
    for c in changes: add_blink(c + 1)                        # blink on expression change
    # ---- brows
    micro = impulse_train(n, peaks, [0.35 + 0.35 * s for s in strengths], 6.0)
    burst = impulse_train(n, spikes, [0.0] * len(spikes), 1.0)    # placeholder shape
    hb = np.zeros(n)
    for p in spikes:                                           # hype burst: 12-frame bump, cooldown by spike spacing
        for k in range(14):
            if p + k < n: hb[p + k] = max(hb[p + k], math.sin(math.pi * k / 13) ** 0.7)
    brow_noise = 0.08 * (N(1.7) + 1)
    S = {k: np.zeros(n) for k in CTRL}
    for i, nm in enumerate(names):
        for k, v in EXPR[nm]["w"].items(): S[k] = S[k] + E[:, i] * v
    wide = np.clip(S["eyes_wide"] + 0.5 * hb, 0, 1)
    S["eyes_wide"] = wide
    S["brow_up_L"] = np.clip(S["brow_up_L"] + micro + 0.5 * hb + brow_noise, 0, 1)
    S["brow_up_R"] = np.clip(S["brow_up_R"] + micro * 0.9 + 0.5 * hb + 0.7 * brow_noise, 0, 1)
    bl = blink * (1 - 0.8 * wide) * (1 - 0.6 * S["eyes_happy"] * 0)
    S["blink_L"] = bl; S["blink_R"] = np.concatenate([[bl[0]], bl[:-1]]) * 0.0 + bl  # exact sync (tiny asym added in rig)
    for k in CTRL:
        S[k] = np.clip(smooth3(S[k][:, None])[:, 0] if not k.startswith("blink") else S[k], 0, 1)
    shape.update(S)

    # ---- bones (degrees -> radians); head split neck 40 / head 60
    B = {}
    def rot(yw=0, pt=0, rl=0):
        a = np.zeros((n, 3)); a[:, AXES["yaw"]] = yw; a[:, AXES["pitch"]] = pt; a[:, AXES["roll"]] = rl
        return np.radians(a)
    B["root"] = rot(0.5 * N(5.0) * amp, 0, 0.4 * N(6))
    B["spine"] = rot(spine_yaw, spine_pitch, spine_roll)
    B["neck"] = rot(0.4 * yaw, 0.4 * pitch, 0.4 * roll)
    B["head"] = rot(0.6 * yaw, 0.6 * pitch, 0.6 * roll)
    B["eye_L"] = rot(eye_yaw, eye_pitch); B["eye_R"] = rot(eye_yaw * 0.98, eye_pitch)

    # ---- secondary: damped springs driven by head/spine accel (mic + cable chain, follow-through)
    def accel(x): v = np.gradient(x); return np.gradient(v)
    drive_x = accel(np.radians(pitch * 0.6 + spine_pitch)) * FPS ** 2
    drive_z = accel(np.radians(roll * 0.6 + spine_roll + yaw * 0.4)) * FPS ** 2
    drive_x = drive_x / (np.percentile(np.abs(drive_x), 95) + 1e-9); drive_z = drive_z / (np.percentile(np.abs(drive_z), 95) + 1e-9)
    drive_x = np.clip(lowpass(drive_x, 0.6), -2, 2); drive_z = np.clip(lowpass(drive_z, 0.6), -2, 2)
    def spring(inp, freq, zeta, gain, tgt=None, sub=4):
        w = 2 * math.pi * freq; x = v = 0.0; out = np.zeros(len(inp)); dt = 1 / FPS / sub
        for i, a in enumerate(inp):
            for _ in range(sub):
                acc = -w * w * (x - (0 if tgt is None else tgt[i]) + gain * a) - 2 * zeta * w * v
                v += acc * dt; x += v * dt
            out[i] = x
        return out
    mic = [spring(drive_x, 3.4, .22, .03), spring(drive_z, 3.0, .22, .03)]
    B["mic"] = np.zeros((n, 3)); B["mic"][:, 0] = mic[0]; B["mic"][:, 2] = mic[1]
    prev = mic
    for ci, (fq, zt) in enumerate([(2.6, .2), (2.1, .18), (1.7, .16)], 1):
        cx = spring(drive_x, fq, zt, .03, tgt=0.5 * prev[0])
        cz = spring(drive_z, fq, zt, .03, tgt=0.5 * prev[1])
        a = np.zeros((n, 3)); a[:, 0] = cx; a[:, 2] = cz; B[f"cable_{ci}"] = a; prev = [cx, cz]
    for k in B: B[k] = np.clip(B[k], -0.3, 0.3) if k in ("mic",) or k.startswith("cable") else B[k]
    return dict(n=n, shape=shape, bone=B, meta=dict(peaks=peaks, spikes=spikes, changes=changes, seed=seed))


# ---------------------------------------------------------------- pose track (v3 arms + khopesh)
def pose_track_from_roles(track, side="left"):
    out = []
    for e in track or []:
        p = ROLE_POSE.get(e["expr"], "idle")
        if p == "point_side": p = "point_" + side
        out.append(dict(t=float(e["t"]), pose=p))
    return out

def ease_back(x):
    x = np.clip(x, 0, 1); c = POSE_BACK
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2

def solve_poses(ptrack, poses, n):
    """per-frame arm-bone quaternions + hand shape keys; eased switches with a small overshoot."""
    if not ptrack: ptrack = [dict(t=0.0, pose="idle")]
    ev = sorted(((float(e["t"]), e["pose"]) for e in ptrack), key=lambda e: e[0])
    if ev[0][0] > 0: ev.insert(0, (0.0, "idle"))
    bones = sorted(poses["idle"]["bones"]); hobjs = sorted(poses["idle"]["keys"])
    def vec(name):
        P = poses[name]
        q = np.array([P["bones"][b]["quat"] for b in bones], float)
        k = np.array([[P["keys"][o].get(kk, 0.0) for kk in ("fist", "point", "open")] for o in hobjs], float)
        return q, k
    Q = np.zeros((n, len(bones), 4)); K = np.zeros((n, len(hobjs), 3))
    cq, ck = vec(ev[0][1]); aq, ak = cq.copy(), ck.copy(); bq, bk = cq.copy(), ck.copy(); f0 = -999
    ei = 1
    for f in range(n):
        while ei < len(ev) and ev[ei][0] * FPS <= f + 1e-6:
            aq, ak = cq.copy(), ck.copy(); bq, bk = vec(ev[ei][1]); f0 = f; ei += 1
            sgn = np.sign(np.sum(aq * bq, axis=1, keepdims=True)); sgn[sgn == 0] = 1; bq = bq * sgn
        y = ease_back((f - f0) / POSE_T) if f0 >= 0 else 1.0
        q = aq + (bq - aq) * y; q /= np.linalg.norm(q, axis=1, keepdims=True)
        k = np.clip(ak + (bk - ak) * min(1.0, (f - f0) / POSE_T if f0 >= 0 else 1.0), 0, 1)
        cq, ck = q, k; Q[f] = q; K[f] = k
    return dict(bones=bones, hobjs=hobjs, Q=Q, K=K)

# ---------------------------------------------------------------- bpy side
def set_engine(scene):
    for eng in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        try: scene.render.engine = eng; return eng
        except TypeError: continue

def apply_and_key(bpy, sol):
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE" and "head" in o.pose.bones)
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and o.data.shape_keys
              and "mouth_A" in o.data.shape_keys.key_blocks]
    n = sol["n"]; bpy.context.scene.frame_start, bpy.context.scene.frame_end = 1, n
    for name, arr in sol["bone"].items():
        pb = arm.pose.bones.get(name)
        if pb is None: continue
        pb.rotation_mode = "XYZ"
        for f in range(n):
            pb.rotation_euler = tuple(arr[f]); pb.keyframe_insert("rotation_euler", frame=f + 1)
    for m in meshes:
        kb = m.data.shape_keys.key_blocks
        for name, arr in sol["shape"].items():
            if name in kb:
                for f in range(n):
                    kb[name].value = float(arr[f]); kb[name].keyframe_insert("value", frame=f + 1)
    ps = sol.get("pose")
    if ps:
        for j, bn in enumerate(ps["bones"]):
            pb = arm.pose.bones.get(bn)
            if pb is None: continue
            pb.rotation_mode = "QUATERNION"
            for f in range(n):
                pb.rotation_quaternion = tuple(ps["Q"][f, j]); pb.keyframe_insert("rotation_quaternion", frame=f + 1)
        for j, on in enumerate(ps["hobjs"]):
            ob = bpy.data.objects.get(on)
            if ob is None or not ob.data.shape_keys: continue
            kb = ob.data.shape_keys.key_blocks
            for i, kk in enumerate(("fist", "point", "open")):
                if kk in kb:
                    for f in range(n):
                        kb[kk].value = float(ps["K"][f, j, i]); kb[kk].keyframe_insert("value", frame=f + 1)
    for act in list(bpy.data.actions):
        for fc in getattr(act, "fcurves", []) if hasattr(act, "fcurves") else []:
            for kp in fc.keyframe_points: kp.interpolation = "LINEAR"
    return arm

def ensure_camera_light(bpy, arm):
    sc = bpy.context.scene
    if not sc.camera:
        cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam")); sc.collection.objects.link(cam)
        cam.location = (0, -6, 1.6); cam.rotation_euler = (math.radians(90), 0, 0); sc.camera = cam
    if not any(o.type == "LIGHT" for o in bpy.data.objects):
        l = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN")); l.data.energy = 3
        l.rotation_euler = (math.radians(50), 0, math.radians(30)); sc.collection.objects.link(l)

def render(blend, sol, outdir, fmt, limit=None, samples=16, engine_override=None, start=1, twos=None, border=None):
    import bpy
    bpy.ops.wm.open_mainfile(filepath=blend)
    sc = bpy.context.scene
    arm = apply_and_key(bpy, sol); ensure_camera_light(bpy, arm)
    if engine_override == "cycles" and "ToonCel" in bpy.data.node_groups:
        print("note: real Slade uses Shader-to-RGB toon (EEVEE only); falling back to EEVEE")
        engine_override = None
    if engine_override == "cycles":     # CPU-friendly: low-sample + denoise (fastest on GPU-less CI)
        sc.render.engine = eng = "CYCLES"; sc.cycles.device = "CPU"; sc.cycles.samples = samples
        sc.cycles.use_denoising = True; sc.cycles.max_bounces = 2; sc.cycles.film_exposure = 1.0
    else:
        eng = set_engine(sc)
        try: sc.eevee.taa_render_samples = samples
        except Exception: pass
        for a, v in (("use_gtao", False), ("use_raytracing", False), ("use_shadows", True), ("use_ssr", False)):
            try: setattr(sc.eevee, a, v)
            except Exception: pass
    sc.render.resolution_x = sc.render.resolution_y = RES; sc.render.resolution_percentage = 100
    sc.render.fps = FPS; sc.render.film_transparent = True
    if border:            # render only this region (fractions x0,y0,x1,y1 from the bottom-left); the frame keeps its full size
        sc.render.use_border = True; sc.render.use_crop_to_border = False
        sc.render.border_min_x, sc.render.border_min_y, sc.render.border_max_x, sc.render.border_max_y = border
    sc.render.image_settings.file_format = "PNG"; sc.render.image_settings.color_mode = "RGBA"
    sc.render.image_settings.compression = 15
    os.makedirs(outdir, exist_ok=True); times = []
    # "on twos": body/pose rendered every 2nd frame; an in-between frame is rendered only when the mouth
    # changes by more than `twos` (lip sync stays on ones), otherwise the previous frame is reused.
    mouth = np.stack([np.asarray(sol["shape"][k]) for k in MOUTHS if k in sol["shape"]], 1) if twos else None
    copied = 0
    for f in range(start, (limit or sol["n"]) + 1):
        if twos and f % 2 == 0 and f > 1 and np.abs(mouth[f - 1] - mouth[f - 2]).max() <= twos \
                and os.path.exists(os.path.join(outdir, f"f_{f - 1:04d}.png")):
            shutil.copyfile(os.path.join(outdir, f"f_{f - 1:04d}.png"), os.path.join(outdir, f"f_{f:04d}.png")); copied += 1
            continue
        sc.frame_set(f); sc.render.filepath = os.path.join(outdir, f"f_{f:04d}.png")
        t0 = time.time(); bpy.ops.render.render(write_still=True); times.append(time.time() - t0)
    return eng, times

def encode(outdir, fmt, dest, audio=None):
    src = ["-framerate", str(FPS), "-i", os.path.join(outdir, "f_%04d.png")]
    if fmt == "webm": cmd = ["ffmpeg", "-y", *src, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "28", dest]
    elif fmt == "prores": cmd = ["ffmpeg", "-y", *src, "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", dest]
    else: return
    subprocess.run(cmd, check=True, capture_output=True)

def main():
    global RES
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True); ap.add_argument("--expr"); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--blend", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "slade.blend"))
    ap.add_argument("--out", default="out_frames"); ap.add_argument("--fmt", default="png", choices=["png", "webm", "prores"])
    ap.add_argument("--rhubarb", action="store_true"); ap.add_argument("--side", type=float, default=1.0)
    ap.add_argument("--samples", type=int, default=8); ap.add_argument("--engine", default="eevee", choices=["eevee", "cycles"]); ap.add_argument("--limit", type=int); ap.add_argument("--start", type=int, default=1, help="first frame to render (resume)")
    ap.add_argument("--border", help="render region x0,y0,x1,y1 as fractions (y from the bottom), e.g. 0.14,0,0.98,0.96")
    ap.add_argument("--twos", type=float, help="render the body on 2s; re-render in-betweens whose mouth keys change more than this (e.g. 0.2)")
    ap.add_argument("--curves", help="also dump solved curves JSON"); ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--pose", help='pose track JSON [{"t": 0.0, "pose": "point_left"}]; default: derived from --expr roles')
    ap.add_argument("--game-side", default="left", choices=["left", "right", "up"], help="screen side of the gameplay for what/places points")
    ap.add_argument("--poses", help="poses.json (default: next to the blend)")
    ap.add_argument("--res", type=int, default=1080)
    ap.add_argument("--turn", type=float, default=0.0, help="constant body yaw in degrees (+ = toward screen right)")
    a = ap.parse_args()
    track = json.load(open(a.expr)) if a.expr else None
    RES = a.res
    sol = solve(a.wav, track, a.seed, a.rhubarb, a.side)
    if a.turn and "root" in sol["bone"]:
        sol["bone"]["root"][:, AXES["yaw"]] += math.radians(a.turn)
    pj = a.poses or os.path.join(os.path.dirname(os.path.abspath(a.blend)), "poses.json")
    if os.path.exists(pj):
        poses = json.load(open(pj))["poses"]
        ptrack = json.load(open(a.pose)) if a.pose else pose_track_from_roles(track, a.game_side)
        sol["pose"] = solve_poses(ptrack, poses, sol["n"])
    if a.curves:
        json.dump(dict(n=sol["n"], shape={k: v.tolist() for k, v in sol["shape"].items()},
                       bone={k: v.tolist() for k, v in sol["bone"].items()}, meta=sol["meta"]), open(a.curves, "w"))
    if a.no_render: return
    eng, times = render(a.blend, sol, a.out, a.fmt, a.limit, a.samples, a.engine, a.start, a.twos,
                        [float(x) for x in a.border.split(',')] if a.border else None)
    print(f"engine={eng} frames={len(times)} mean_s={np.mean(times):.3f}")
    json.dump(times, open(os.path.join(a.out, "render_times.json"), "w"))
    if a.fmt != "png": encode(a.out, a.fmt, os.path.join(a.out, "slade." + ("webm" if a.fmt == "webm" else "mov")))

if __name__ == "__main__":
    main()
