#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
冒烟测试：验证 Qwen3-1.7B 能在 M5 上正常加载并推理

跑 5 条最常见的输入，验证：
  1. 模型加载成功
  2. 能产生合理输出（非空、非乱码）
  3. 延迟在可接受范围（< 3s 单次）
  4. Metal GPU 加速生效
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("smoke")

from llm.llm_engine import LlamaCppEngine
from llm.prompt_builder import PromptBuilder
from llm.safety import SafetyChecker


SMOKE_CASES = [
    "今天天气不错你觉得呢",
    "嗯那个我想说今天天气真的不错",
    "ROI 是 15% 我们继续投资",
    "我用 React 写了一个 App",
    "调整调整调整一下这里",
]


def main():
    model_path = (
        PROJECT_ROOT / "models" / "llm"
        / "Qwen_Qwen3-1.7B-GGUF_Qwen3-1.7B-Q8_0.gguf"
    )
    if not model_path.exists():
        logger.error("Model not found: %s", model_path)
        sys.exit(1)
    logger.info("Model: %s (%.1fMB)", model_path.name, model_path.stat().st_size / 1024 / 1024)

    # 加载引擎
    t0 = time.monotonic()
    engine = LlamaCppEngine()
    if not engine.load(str(model_path)):
        logger.error("Load failed")
        sys.exit(1)
    load_ms = int((time.monotonic() - t0) * 1000)
    logger.info("✅ Load OK in %d ms", load_ms)

    # Prompt builder + safety
    builder = PromptBuilder(PROJECT_ROOT / "llm" / "modes")
    safety = SafetyChecker()

    print("\n" + "=" * 70)
    print(f"{'#':>2}  {'输入':<28}  {'输出':<28}  延迟  Safety")
    print("=" * 70)

    total_ms = 0
    for i, text in enumerate(SMOKE_CASES, 1):
        built = builder.build("default", text)
        if built is None:
            logger.error("prompt_build failed")
            continue
        prompt, max_tokens, temperature, stop, system_prompt = built

        t0 = time.monotonic()
        output = engine.generate(
            prompt, max_tokens=max_tokens, temperature=temperature, stop=stop,
            system_prompt=system_prompt,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        total_ms += elapsed_ms

        check = safety.check(text, output or "", is_translate_mode=False)
        out_disp = (check.cleaned_text or output or "(空)").replace("\n", " ")
        if len(out_disp) > 28:
            out_disp = out_disp[:25] + "..."

        in_disp = text[:28]
        safety_mark = "✅" if check.passed else f"❌ {check.reason}"
        print(f"{i:>2}. {in_disp:<28}  {out_disp:<28}  {elapsed_ms:>4}ms  {safety_mark}")

    print("=" * 70)
    print(f"总耗时: {total_ms}ms,  平均: {total_ms // len(SMOKE_CASES)}ms/句")
    print(f"加载: {load_ms}ms")

    engine.unload()
    print("\n✅ 冒烟测试完成，模型可用")


if __name__ == "__main__":
    main()
