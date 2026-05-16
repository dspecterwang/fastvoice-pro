#!/bin/bash
# FastVoice Pro - 下载候选 LLM GGUF 模型（带断点续传 + 多镜像 fallback）
set -e

cd "$(dirname "$0")/.."
MODEL_DIR=models/llm
mkdir -p "$MODEL_DIR"

MIRROR_PRIMARY="https://hf-mirror.com"
MIRROR_FALLBACK="https://huggingface.co"

# (repo, file, target_size_bytes)
MODELS=(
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
  local target="${rest##*::}"
  local out="${MODEL_DIR}/$(echo "$repo" | tr '/' '_')_${file}"

  for attempt in 1 2 3 4 5; do
    local cur=0
    [ -f "$out" ] && cur=$(stat -f%z "$out" 2>/dev/null || stat -c%s "$out")
    if [ "$cur" -ge "$target" ]; then
      echo "[OK] ${out##*/}"
      return 0
    fi

    local mirror="$MIRROR_PRIMARY"
    [ "$attempt" -gt 2 ] && mirror="$MIRROR_FALLBACK"

    echo "[$(date +%H:%M:%S)] [try $attempt] $(basename "$out") cur=$cur target=$target via $mirror"
    curl -L -C - --retry 3 --retry-delay 5 --connect-timeout 30 \
      --max-time 1200 \
      -o "$out" "${mirror}/${repo}/resolve/main/${file}" || true
    sleep 3
  done

  local final=$(stat -f%z "$out" 2>/dev/null || stat -c%s "$out")
  if [ "$final" -ge "$target" ]; then
    return 0
  fi
  echo "[FAIL] $(basename "$out") final=$final/$target"
  return 1
}

echo "=== Downloading 4 candidate LLM models ==="
for entry in "${MODELS[@]}"; do
  download_one "$entry" &
done
wait

echo
echo "=== Final status ==="
ls -lh "$MODEL_DIR"/*.gguf 2>/dev/null
