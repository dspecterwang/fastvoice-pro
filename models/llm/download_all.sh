#!/bin/bash
# FastVoice Pro 基准测试模型并行下载
# 4 个候选 GGUF 模型，下载到 fastvoice-pro/models/llm/

set -e
MIRROR="https://hf-mirror.com"
LOG=~/Documents/claude/fastvoice-pro/models/llm/download.log
echo "===== Download started at $(date) =====" > "$LOG"

# 4 个候选模型 (HuggingFace repo / file)
MODELS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF qwen2.5-0.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF qwen2.5-1.5b-instruct-q4_k_m.gguf"
  "Qwen/Qwen2.5-3B-Instruct-GGUF qwen2.5-3b-instruct-q4_k_m.gguf"
  "Qwen/Qwen3-1.7B-GGUF Qwen3-1.7B-Q4_K_M.gguf"
)

cd ~/Documents/claude/fastvoice-pro/models/llm

for entry in "${MODELS[@]}"; do
  REPO=$(echo "$entry" | awk '{print $1}')
  FILE=$(echo "$entry" | awk '{print $2}')
  URL="${MIRROR}/${REPO}/resolve/main/${FILE}"
  OUTNAME=$(echo "$REPO" | tr '/' '_')_${FILE}
  
  if [ -f "$OUTNAME" ] && [ -s "$OUTNAME" ]; then
    SIZE=$(stat -f%z "$OUTNAME" 2>/dev/null || stat -c%s "$OUTNAME")
    if [ "$SIZE" -gt 100000000 ]; then
      echo "[SKIP] $OUTNAME already exists ($SIZE bytes)" | tee -a "$LOG"
      continue
    fi
  fi
  
  echo "[DOWNLOAD] $URL -> $OUTNAME" | tee -a "$LOG"
  curl -L -C - --retry 5 --retry-delay 3 \
    -o "$OUTNAME" "$URL" 2>&1 | tail -2 >> "$LOG" &
  echo "  → PID $!" >> "$LOG"
done

wait
echo "===== Download finished at $(date) =====" >> "$LOG"
ls -lh *.gguf 2>/dev/null | tee -a "$LOG"
