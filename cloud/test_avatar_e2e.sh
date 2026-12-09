#!/usr/bin/env bash
# End-to-end G30 avatar test on synthetic media (no secrets, nothing private):  test_avatar_e2e.sh [SLADE_PY] [res]
# 6 s 1080x1920 test episode + synthetic voice -> g30_avatar.py -> avatar QA codes must be empty, frame 0 unchanged.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; PYB="${1:-${SLADE_PY:-python3}}"; RES="${2:-320}"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
ffmpeg -nostdin -v error -y -f lavfi -i "testsrc2=s=1080x1920:r=30" -f lavfi -i "sine=f=220:d=6" -t 6 -pix_fmt yuv420p -c:v libx264 -preset ultrafast -c:a aac "$T/ep.mp4"
python3 - "$T" <<'PY'
import json, math, sys, numpy as np, wave
d = sys.argv[1]; sr = 24000; t = np.arange(6 * sr) / sr
env = sum(np.exp(-((t - c) / .08) ** 2) for c in np.arange(.3, 5.8, .25))
y = (np.sin(2 * math.pi * 140 * t) + .4 * np.sin(2 * math.pi * 280 * t)) * env * .3
with wave.open(d + "/vo.wav", "w") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes((y * 32767).astype(np.int16).tobytes())
roles = ["hook", "what", "places", "funny", "punch", "cta"]
json.dump({"lines": [{"role": r, "text": "x"} for r in roles]}, open(d + "/script.json", "w"))
json.dump({"voice": {"tempo": 1.0}, "captions": [{"t0": i * 1.0 + .05, "t1": i + .9, "line": i, "text": "x"} for i in range(6)]}, open(d + "/qa.json", "w"))
PY
python3 -c "import sys,subprocess;sys.exit(0)"
ffmpeg -nostdin -v error -y -i "$T/ep.mp4" -frames:v 1 -f rawvideo -pix_fmt gray "$T/f0_before.raw"
python3 "$HERE/g30_avatar.py" --mp4 "$T/ep.mp4" --vo "$T/vo.wav" --script "$T/script.json" --qa "$T/qa.json" --work "$T/w" --py "$PYB" \
  --res "$RES" --preset ultrafast --crf 28 --out "$T/g30test.mp4" --report "$T/g30test.avatar.json"
ffmpeg -nostdin -v error -y -i "$T/g30test.mp4" -frames:v 1 -f rawvideo -pix_fmt gray "$T/f0_after.raw"
python3 - "$T" "$HERE" <<'PY'
import json, sys, numpy as np
d, here = sys.argv[1:3]; sys.path.insert(0, here); import qa_media as Q
r = json.load(open(d + "/g30test.avatar.json")); c, w = Q.avatar_codes(r)
a = np.fromfile(d + "/f0_before.raw", np.uint8).astype(int); b = np.fromfile(d + "/f0_after.raw", np.uint8).astype(int)
f0 = float(np.abs(a - b)[1080 * 700:].mean())          # lower part of frame 0 (where the avatar would be) must be untouched
print("avatar report:", json.dumps({k: r.get(k) for k in ("status", "first_visible_frame", "bbox", "pose_bbox", "extreme_frames", "render_s", "rendered", "frames")}))
print("codes", c, "warn", w, "frame0_diff %.2f" % f0)
sys.exit(1 if (r.get("status") != "ok" or c or f0 > 2.0) else 0)
PY
[ -n "${KEEP_OUT:-}" ] && cp "$T/g30test.mp4" "$T/g30test.avatar.json" "$KEEP_OUT/" || true
echo "AVATAR E2E PASS"
