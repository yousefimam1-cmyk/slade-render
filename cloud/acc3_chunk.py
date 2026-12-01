#!/usr/bin/env python3
"""acc3_chunk.py cmd.json outdir  (cwd = the unpacked bundle). cmd.json = {"cmd": [...ffmpeg args, {THR} placeholders], "out": "out.h264", "n": frames}.
Runs the exact ffmpeg graph the PC would run, checks the frame count, copies out.h264 + info.json to outdir."""
import json, os, shutil, subprocess, sys, time
j = json.load(open(sys.argv[1], encoding="utf-8")); od = sys.argv[2]; thr = str(os.cpu_count() or 4)
cmd = [str(c).replace("{THR}", thr) for c in j["cmd"]]
print("STEP chunk", j.get("id"), "frames", j["n"], "vCPU", thr, flush=True)
t0 = time.time(); r = subprocess.run(cmd); dt = time.time() - t0
if r.returncode: print("FAIL ffmpeg rc", r.returncode); sys.exit(1)
got = int(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", "-f", "h264", j["out"]]).decode().strip().split(",")[0])
print("CHUNK", j.get("id"), "frames", got, "expected", j["n"], "sec", round(dt, 1), "fps", round(got / dt, 2), flush=True)
if got != j["n"]: print("FAIL frame count"); sys.exit(1)
shutil.copy(j["out"], os.path.join(od, "out.h264")); json.dump(dict(id=j.get("id"), frames=got, sec=round(dt, 2), fps=round(got / dt, 3), vcpu=int(thr)), open(os.path.join(od, "info.json"), "w"))
print("OK  chunk", j.get("id"))
