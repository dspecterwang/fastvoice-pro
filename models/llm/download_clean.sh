#!/bin/bash
# 串行下载 + 完成才删除 .partial 标记（防 race）
set -u
MIRROR="https://hf-mirror.com"
DIR=~/Documents/claude/fastvoice-pro/models/llm
LOG=$DIR/download_clean.log
echo "===== clean start at $(date) =====" > "$LOG"

declare -a JOBS=(
  "Qwen/Qwen2.5-0.5B-Instruct-GGUF::qwen2.5-0.5b-instruct-q4_k_m.gguf::491400032"
  "Qwen/Qwen2.5-1.5B-Instruct-GGUF::qwen2.5-1.5b-instruct-q4_k_m.gguf::1117320736"
  "Qwen/Qwen2.5-3B-Instruct-GGUF::qwen2.5-3b-instruct-q4_k_m.gguf::2104932768"
  "Qwen/Qwen3-1.7B-GGUF::Qwen3-1.7B-Q8_0.gguf::1834426016"
)

for entry in "${JOBS[@]}"; do
  repo="${entry%%::*}"
  rest="${entry#*::}"
  file="${rest%%::*}"
  target="${rest##*::}"
  out="$DIR/$(echo "$repo" | tr '/' '_')_${file}"
  
  for try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    cur=0
    [ -f "$out" ] && cur=$(stat -f%z "$out")
    if [ "$cur" -ge "$target" ]; then
      # 多余的截断回目标大小（防 append 超出）
      if [ "$cur" -gt "$target" ]; then
        echo "[$(date +%H:%M:%S)] [TRIM] $(basename $out) $cur > $target, truncating" >> "$LOG"
        # 重下不截断（hash 会错），强制重新拉
        rm "$out"
        cur=0
      else
        echo "[$(date +%H:%M:%S)] [DONE] $(basename $out)" >> "$LOG"
        break
      fi
    fi
    pct=$((cur * 100 / target))
    echo "[$(date +%H:%M:%S)] [try $try] $(basename $out) $pct% ($cur/$target)" >> "$LOG"
    curl -L -C - --retry 3 --retry-delay 5 --connect-timeout 30 --max-time 1500 \
      -s -o "$out" "${MIRROR}/${repo}/resolve/main/${file}" 2>/dev/null
    sleep 5
  done
done

echo "===== clean done at $(date) =====" >> "$LOG"
ls -lh "$DIR"/*.gguf 2>/dev/null >> "$LOG"
