#!/bin/bash
MIRROR="https://hf-mirror.com"
LOG=~/Documents/claude/fastvoice-pro/models/llm/download_v2.log
echo "===== v2 download at $(date) =====" > "$LOG"

# 修正后的清单：用稳定可用的 Q4 GGUF 源
MODELS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF qwen2.5-0.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF qwen2.5-1.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-3B-Instruct-GGUF qwen2.5-3b-instruct-q4_k_m.gguf"
  "Qwen/Qwen3-1.7B-GGUF Qwen3-1.7B-Q8_0.gguf"
)

cd ~/Documents/claude/fastvoice-pro/models/llm

for entry in "${MODELS[@]}"; do
  REPO=$(echo "$entry" | awk '{print $1}')
  FILE=$(echo "$entry" | awk '{print $2}')
  URL="${MIRROR}/${REPO}/resolve/main/${FILE}"
  OUTNAME=$(echo "$REPO" | tr '/' '_')_${FILE}
  
  echo "[DL] $OUTNAME from $URL" | tee -a "$LOG"
  curl -L -C - --retry 5 --retry-delay 3 --connect-timeout 30 \
    --progress-bar -o "$OUTNAME" "$URL" >> "$LOG" 2>&1 &
done

wait
echo "===== Done at $(date) =====" >> "$LOG"
ls -lh *.gguf >> "$LOG" 2>&1
