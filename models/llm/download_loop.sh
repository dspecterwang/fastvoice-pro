#!/bin/bash
# 持续循环重试，直到 4 个文件都达到目标大小
MIRROR="https://hf-mirror.com"
LOG=download_loop.log
echo "===== loop start at $(date) =====" > "$LOG"
cd ~/Documents/claude/fastvoice-pro/models/llm

declare -a JOBS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF::qwen2.5-0.5b-instruct-q4_k_m.gguf::491400032"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF::qwen2.5-1.5b-instruct-q4_k_m.gguf::1117320736"
  "Qwen/Qwen2.5-3B-Instruct-GGUF::qwen2.5-3b-instruct-q4_k_m.gguf::2104932768"
  "Qwen/Qwen3-1.7B-GGUF::Qwen3-1.7B-Q8_0.gguf::1834426016"
)

for round in $(seq 1 50); do
  all_done=true
  for entry in "${JOBS[@]}"; do
    repo="${entry%%::*}"
    rest="${entry#*::}"
    file="${rest%%::*}"
    target="${rest##*::}"
    out=$(echo "$repo" | tr '/' '_')_${file}
    cur=0
    [ -f "$out" ] && cur=$(stat -f%z "$out")
    if [ "$cur" -lt "$target" ]; then
      all_done=false
      pct=$((cur * 100 / target))
      echo "[$(date +%H:%M:%S)] [r$round] $out $pct% ($cur/$target)" >> "$LOG"
      curl -L -C - --retry 3 --retry-delay 5 --connect-timeout 30 \
        --max-time 600 -s -o "$out" "${MIRROR}/${repo}/resolve/main/${file}" 2>/dev/null &
    fi
  done
  wait
  if [ "$all_done" = "true" ]; then
    echo "[$(date +%H:%M:%S)] ALL DONE at round $round" >> "$LOG"
    break
  fi
  sleep 5
done

echo "===== loop end at $(date) =====" >> "$LOG"
ls -lh *.gguf >> "$LOG"
