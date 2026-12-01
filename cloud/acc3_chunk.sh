#!/usr/bin/env bash
# acc3 chunk job:  acc3_chunk.sh <id> <dir with ID.tar.enc> <outdir>   env RENDER_KEY. Output <outdir>/<id>.out.tar.enc = out.h264 + info.json
set -euo pipefail
ID="$1"; IN="$(cd "$2" && pwd)"; OUT="$3"; HERE="$(cd "$(dirname "$0")" && pwd)"
[[ "$ID" =~ ^[A-Za-z0-9_-]{1,40}$ ]] || { echo "bad id"; exit 2; }
[ -n "${RENDER_KEY:-}" ] || { echo "RENDER_KEY missing"; exit 2; }
RENDER_KEY="$(printf '%s' "$RENDER_KEY" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | tr -d '\r\n')"; export RENDER_KEY
OSSL=(openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 -pass env:RENDER_KEY)
mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"; W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
mkdir -p "$W/b" "$W/pkg"
"${OSSL[@]}" -d -in "$IN/$ID.tar.enc" | tar -C "$W/b" --no-same-owner -xf -
rc=0
( cd "$W/b" && python3 "$HERE/acc3_chunk.py" cmd.json "$W/pkg" ) > "$W/pkg/render.log" 2>&1 || rc=$?
grep -E '^(STEP |PROGRESS |OK |FAIL |CHUNK )' "$W/pkg/render.log" || true     # public log: progress only
tar -C "$W/pkg" -cf - . | "${OSSL[@]}" -e -salt -out "$OUT/$ID.out.tar.enc"
echo "encrypted output $ID rc=$rc $(du -h "$OUT/$ID.out.tar.enc" | cut -f1)"
exit $rc
