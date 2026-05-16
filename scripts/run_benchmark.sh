#!/bin/bash
# FastVoice Pro - 运行 LLM 基准测试
set -e

cd "$(dirname "$0")/.."
PROJECT_ROOT=$(pwd)

echo "=== FastVoice Pro Benchmark ==="
echo "Project: $PROJECT_ROOT"
echo

# 检查模型
GGUF_COUNT=$(ls models/llm/*.gguf 2>/dev/null | wc -l | tr -d ' ')
if [ "$GGUF_COUNT" -eq 0 ]; then
  echo "ERROR: No GGUF models in models/llm/"
  echo "Run scripts/download_llm.sh first"
  exit 1
fi
echo "Found $GGUF_COUNT GGUF models"

# 检查 venv（沿用 v1.5.8 venv）
if [ -d "../fastvoice/venv" ]; then
  source ../fastvoice/venv/bin/activate
  echo "Using venv from ../fastvoice/venv"
fi

# 检查 llama-cpp-python
if ! python3 -c "import llama_cpp" 2>/dev/null; then
  echo "Installing llama-cpp-python (Metal)..."
  CMAKE_ARGS="-DLLAMA_METAL=on" pip install --upgrade --force-reinstall llama-cpp-python
fi

# 跑基准测试
python3 -m benchmark.run_benchmark "$@"
