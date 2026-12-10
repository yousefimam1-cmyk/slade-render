#!/usr/bin/env python3
"""PC side of voice.yml: download + decrypt release voice-<name> into Videos\\Voice, then delete the release.
  python pull_voice.py <name>   (needs GH_RENDER_TOKEN + RENDER_KEY, same as the render farm)"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import rf_pc, rf_cloud_pc
REPO = os.environ.get("SLADE_RENDER_REPO", "yousefimam1-cmyk/slade-render")

def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "slade_voice_v1"; tag = "voice-" + name
    out = os.path.join(os.path.expanduser("~"), "Videos", "Voice"); os.makedirs(out, exist_ok=True)
    gh = rf_cloud_pc.GH(repo=REPO, log=print); rel = gh.release_by_tag(tag)
    if not rel: sys.exit(f"no release {tag} yet (voice job still running?)")
    tmp = tempfile.mkdtemp(prefix="voice_", dir=out)
    for a in gh._assets(rel):
        dest = os.path.join(tmp, a["name"]); url = f"{gh.api}/repos/{REPO}/releases/assets/{a['id']}"
        for hop in range(3):
            st, hd = gh.t.download(url, dest, gh._h({"Accept": "application/octet-stream"}) if hop == 0 else {"User-Agent": "slade-hub-rf-cloud"}, timeout=1800)
            if st in (301, 302, 303, 307, 308) and hd.get("location"): url = hd["location"]; continue
            break
        if st != 200: sys.exit(f"download failed: {a['name']} (HTTP {st})")
        final = os.path.join(out, a["name"][:-4]); rf_pc.dec_file(dest, final); os.remove(dest); print("saved", final, flush=True)
    os.rmdir(tmp); gh.delete_release(tag); print("DONE", out)

if __name__ == "__main__": main()
