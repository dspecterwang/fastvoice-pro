#!/bin/bash
set -u
MIRROR="https://hf-mirror.com"
DIR=~/Documents/claude/fastvoice-pro/models/llm
LOG=$DIR/download_qwen3.log
echo "===== Qwen3-1.7B only at $(date) =====" > "$LOG"

REPO="Qwen/Qwen3-1.7B-GGUF"
FILE="Qwen3-1.7B-Q8_0.gguf"
TARGET=1834426016
OUT="$DIR/$(echo "$REPO" | tr '/' '_')_${FILE}"

for try in $(seq 1 30); do
  cur=0
  [ -f "$OUT" ] && cur=$(stat -f%z "$OUT")
  if [ "$cur" -ge "$TARGET" ]; then
    if [ "$cur" -gt "$TARGET" ]; then
      rm "$OUT"; cur=0
    else
      echo "[$(date +%H:%M:%S)] [DONE] $cur bytes" >> "$LOG"; break
    fi
  fi
  pct=$((cur * 100 / TARGET))
  echo "[$(date +%H:%M:%S)] [try $try] $pct% ($cur/$TARGET)" >> "$LOG"
  curl -L -C - --retry 3 --retry-delay 5 --connect-timeout 30 --max-time 1500 \
    -s -o "$OUT" "${MIRROR}/${REPO}/resolve/main/${FILE}" 2>/dev/null
  sleep 5
done

ls -lh "$OUT" >> "$LOG" 2>&1
