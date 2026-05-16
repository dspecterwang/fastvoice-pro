#!/bin/bash
MIRROR="https://hf-mirror.com"
LOG=~/Documents/claude/fastvoice-pro/models/llm/download_v3.log
echo "===== v3 sequential resume at $(date) =====" > "$LOG"

cd ~/Documents/claude/fastvoice-pro/models/llm

# 串行下载更稳，避免并发被限流
declare -a MODELS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF::qwen2.5-0.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF::qwen2.5-1.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-3B-Instruct-GGUF::qwen2.5-3b-instruct-q4_k_m.gguf"
  "Qwen/Qwen3-1.7B-GGUF::Qwen3-1.7B-Q8_0.gguf"
)

for entry in "${MODELS[@]}"; do
  REPO="${entry%%::*}"
  FILE="${entry##*::}"
  URL="${MIRROR}/${REPO}/resolve/main/${FILE}"
  OUTNAME=$(echo "$REPO" | tr '/' '_')_${FILE}
  
  for attempt in 1 2 3 4 5; do
    echo "[$(date +%H:%M:%S)] [DL try $attempt] $OUTNAME" | tee -a "$LOG"
    if curl -L -C - --retry 5 --retry-delay 5 --connect-timeout 30 --max-time 1800 \
       -s -o "$OUTNAME" "$URL"; then
      SIZE=$(stat -f%z "$OUTNAME" 2>/dev/null)
      echo "  → done, size=$SIZE" | tee -a "$LOG"
      break
    else
      echo "  → fail, retry..." | tee -a "$LOG"
      sleep 10
    fi
  done
done

echo "===== v3 done at $(date) =====" >> "$LOG"
ls -lh *.gguf 2>&1 | tee -a "$LOG"
