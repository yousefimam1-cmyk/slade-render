#!/usr/bin/env python3
"""Pick Slade's own voice from a mic track (voice.yml).
  voice_pick.py <mic16k.wav> <segs_out.json> [--ref ref_embed.npy]
Speech found with webrtcvad, each 1.6 s window embedded with resemblyzer. His voice = the dominant
speaker on his own mic (centroid refined twice). Windows that don't match him (crew bleed, game voice)
are dropped. Prints ONLY numbers (public log)."""
import json, sys, wave
import numpy as np
import webrtcvad
from resemblyzer import VoiceEncoder

SR = 16000

def load(p):
    w = wave.open(p); a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16); w.close(); return a

def speech_regions(a, vad):
    fr = int(SR * .03); flags = []
    for i in range(0, len(a) - fr, fr):
        flags.append(vad.is_speech(a[i:i + fr].tobytes(), SR))
    regs, s = [], None
    for k, f in enumerate(flags + [False]):
        t = k * .03
        if f and s is None: s = t
        if not f and s is not None:
            if regs and s - regs[-1][1] < .35: regs[-1][1] = t
            else: regs.append([s, t])
            s = None
    return [r for r in regs if r[1] - r[0] >= 1.2]

def main():
    src, out = sys.argv[1], sys.argv[2]
    ref = sys.argv[sys.argv.index("--ref") + 1] if "--ref" in sys.argv else None
    a = load(src); vad = webrtcvad.Vad(2); enc = VoiceEncoder("cpu")
    regs = speech_regions(a, vad)
    wins = []
    for s, e in regs:
        t = s
        while t + 1.6 <= e + .01:
            seg = a[int(t * SR):int((t + 1.6) * SR)].astype(np.float32) / 32768
            rms = float(np.sqrt((seg ** 2).mean()) + 1e-9)
            if rms > .004 and np.abs(seg).max() < .99: wins.append((t, rms, enc.embed_utterance(seg)))
            t += 1.6
    if len(wins) < 20:
        json.dump({"segs": [], "speech_min": 0, "kept_min": 0}, open(out, "w")); print("speech_windows", len(wins), "kept 0"); return
    E = np.stack([w[2] for w in wins])
    c = np.load(ref) if ref else np.median(E, axis=0)
    for _ in range(3):
        sim = E @ c / (np.linalg.norm(E, axis=1) * np.linalg.norm(c))
        c = E[sim > np.quantile(sim, .4)].mean(axis=0)
    sim = E @ c / (np.linalg.norm(E, axis=1) * np.linalg.norm(c))
    keep = [(w[0], float(s)) for w, s in zip(wins, sim) if s > .78]
    segs = []
    for t, s in keep:
        if segs and t - segs[-1]["e"] < .05: segs[-1]["e"] = t + 1.6; segs[-1]["sims"].append(s)
        else: segs.append({"s": t, "e": t + 1.6, "sims": [s]})
    segs = [{"s": round(g["s"], 2), "e": round(g["e"], 2), "sim": round(float(np.mean(g["sims"])), 3)} for g in segs if g["e"] - g["s"] >= 3.2]
    kept = sum(g["e"] - g["s"] for g in segs)
    json.dump({"segs": segs, "speech_min": round(len(wins) * 1.6 / 60, 1), "kept_min": round(kept / 60, 1),
               "other_share": round(float((sim <= .70).mean()), 2)}, open(out, "w"))
    np.save(out + ".centroid.npy", c)
    print("speech_min", round(len(wins) * 1.6 / 60, 1), "kept_min", round(kept / 60, 1), "other_voice_share", round(float((sim <= .70).mean()), 2))

if __name__ == "__main__": main()
