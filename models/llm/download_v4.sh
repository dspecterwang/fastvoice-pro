#!/bin/bash
MIRROR="https://hf-mirror.com"
LOG=~/Documents/claude/fastvoice-pro/models/llm/download_v4.log
echo "===== v4 robust at $(date) =====" > "$LOG"
cd ~/Documents/claude/fastvoice-pro/models/llm

# (repo, file, expected_size)
declare -a JOBS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF::qwen2.5-0.5b-instruct-q4_k_m.gguf::491400032"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF::qwen2.5-1.5b-instruct-q4_k_m.gguf::1117320736"
  "Qwen/Qwen2.5-3B-Instruct-GGUF::qwen2.5-3b-instruct-q4_k_m.gguf::2104932768"
  "Qwen/Qwen3-1.7B-GGUF::Qwen3-1.7B-Q8_0.gguf::1834426016"
)

download_one() {
  local entry="$1"
  local repo="${entry%%::*}"
  local rest="${entry#*::}"
  local file="${rest%%::*}"
  local target_size="${rest##*::}"
  local url="${MIRROR}/${repo}/resolve/main/${file}"
  local out=$(echo "$repo" | tr '/' '_')_${file}
  
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    local cur_size=0
    [ -f "$out" ] && cur_size=$(stat -f%z "$out")
    if [ "$cur_size" -ge "$target_size" ]; then
      echo "[$(date +%H:%M:%S)] [OK] $out ($cur_size/$target_size)" >> "$LOG"
      return 0
    fi
    echo "[$(date +%H:%M:%S)] [try $attempt] $out cur=$cur_size target=$target_size" >> "$LOG"
    curl -L -C - --retry 3 --retry-delay 5 --connect-timeout 30 \
      -s -o "$out" "$url" 2>/dev/null
    sleep 3
  done
  
  local final=$(stat -f%z "$out" 2>/dev/null)
  if [ "$final" -ge "$target_size" ]; then
    return 0
  fi
  echo "[FAIL] $out final=$final/$target_size" >> "$LOG"
  return 1
}

# 并发下载（最多3个，第4个串行）
download_one "${JOBS[0]}" &
P1=$!
download_one "${JOBS[1]}" &
P2=$!
wait $P1 $P2
download_one "${JOBS[2]}" &
P3=$!
download_one "${JOBS[3]}" &
P4=$!
wait $P3 $P4

echo "===== v4 done at $(date) =====" >> "$LOG"
ls -lh *.gguf >> "$LOG" 2>&1
