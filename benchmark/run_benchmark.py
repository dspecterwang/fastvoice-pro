#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FastVoice Pro - LLM 选型基准测试

用法:
  python -m benchmark.run_benchmark --models all --runs 5
  python -m benchmark.run_benchmark --model qwen2.5-1.5b
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from llm.llm_engine import LlamaCppEngine
from llm.prompt_builder import PromptBuilder
from llm.safety import SafetyChecker

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("benchmark")


@dataclass
class TestRun:
    case_id: str
    model: str
    run_idx: int
    input_text: str
    output_text: str
    expected_pattern: Optional[str] = None
    expected_contains: List[str] = field(default_factory=list)
    expected_not_contains: List[str] = field(default_factory=list)
    expected_must_contain: List[str] = field(default_factory=list)
    safety_passed: bool = True
    safety_reason: str = ""
    elapsed_ms: int = 0
    pass_pattern: Optional[bool] = None
    pass_contains: bool = True
    pass_not_contains: bool = True
    pass_must_contain: bool = True
    notes: str = ""


def load_test_cases(path: Path) -> list:
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data["cases"]


def evaluate(run: TestRun) -> TestRun:
    out = run.output_text

    if run.expected_pattern:
        run.pass_pattern = bool(re.search(run.expected_pattern, out))

    for s in run.expected_contains:
        if s not in out:
            run.pass_contains = False

    for s in run.expected_not_contains:
        if s in out:
            run.pass_not_contains = False

    for s in run.expected_must_contain:
        if s not in out:
            run.pass_must_contain = False

    return run


def run_single(engine, prompt_builder, safety, case: dict, model_name: str, run_idx: int) -> TestRun:
    mode = case.get("mode", "default")
    input_text = case["input"]

    built = prompt_builder.build(mode, input_text)
    if built is None:
        return TestRun(
            case_id=case["id"], model=model_name, run_idx=run_idx,
            input_text=input_text, output_text="",
            notes="prompt_build_failed",
        )

    prompt, max_tokens, temperature, stop, system_prompt = built

    t0 = time.monotonic()
    output = engine.generate(
        prompt, max_tokens=max_tokens, temperature=temperature, stop=stop,
        system_prompt=system_prompt,
    )
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    is_translate = prompt_builder.is_translate_mode(mode)
    safety_result = safety.check(input_text, output or "", is_translate_mode=is_translate)

    run = TestRun(
        case_id=case["id"],
        model=model_name,
        run_idx=run_idx,
        input_text=input_text,
        output_text=safety_result.cleaned_text or output or "",
        expected_pattern=case.get("expected_pattern"),
        expected_contains=case.get("expected_contains", []),
        expected_not_contains=case.get("expected_not_contains", []),
        expected_must_contain=case.get("expected_must_contain", []),
        safety_passed=safety_result.passed,
        safety_reason=safety_result.reason,
        elapsed_ms=elapsed_ms,
        notes=case.get("notes", ""),
    )
    return evaluate(run)


def discover_models(models_dir: Path) -> List[Path]:
    return sorted(models_dir.glob("*.gguf"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models-dir", default=str(PROJECT_ROOT / "models" / "llm"))
    parser.add_argument("--cases", default=str(PROJECT_ROOT / "benchmark" / "test_cases.yaml"))
    parser.add_argument("--runs", type=int, default=3, help="每个用例每个模型跑几次")
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "benchmark" / "reports"))
    parser.add_argument("--filter-model", default=None, help="只跑文件名包含此字符串的模型")
    args = parser.parse_args()

    models_dir = Path(args.models_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    cases = load_test_cases(Path(args.cases))
    logger.info("Loaded %d test cases", len(cases))

    models = discover_models(models_dir)
    if args.filter_model:
        models = [m for m in models if args.filter_model.lower() in m.name.lower()]
    if not models:
        logger.error("No GGUF models found in %s", models_dir)
        sys.exit(1)
    logger.info("Found %d models: %s", len(models), [m.name for m in models])

    prompt_builder = PromptBuilder(PROJECT_ROOT / "llm" / "modes")
    safety = SafetyChecker()

    all_runs: List[TestRun] = []

    for model_path in models:
        engine = LlamaCppEngine()
        if not engine.load(str(model_path)):
            logger.error("Failed to load %s, skip", model_path.name)
            continue

        try:
            for case in cases:
                for run_idx in range(args.runs):
                    run = run_single(engine, prompt_builder, safety, case, model_path.stem, run_idx)
                    logger.info(
                        "[%s][%s] run %d: %dms, safety=%s",
                        model_path.stem[:20], run.case_id, run_idx,
                        run.elapsed_ms, run.safety_passed,
                    )
                    all_runs.append(run)
        finally:
            engine.unload()

    # 写报告
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"benchmark_{timestamp}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump([asdict(r) for r in all_runs], f, ensure_ascii=False, indent=2)
    logger.info("Written: %s", json_path)

    # 简要汇总
    summary = {}
    for r in all_runs:
        if r.model not in summary:
            summary[r.model] = {"total": 0, "safety_passed": 0, "avg_ms": 0, "ms_list": []}
        s = summary[r.model]
        s["total"] += 1
        if r.safety_passed:
            s["safety_passed"] += 1
        s["ms_list"].append(r.elapsed_ms)

    print("\n========== Benchmark Summary ==========")
    for model, s in summary.items():
        avg_ms = sum(s["ms_list"]) / max(len(s["ms_list"]), 1)
        p95_ms = sorted(s["ms_list"])[int(len(s["ms_list"]) * 0.95)] if s["ms_list"] else 0
        safety_rate = s["safety_passed"] / max(s["total"], 1) * 100
        print(f"{model}:")
        print(f"  total runs: {s['total']}")
        print(f"  safety pass rate: {safety_rate:.1f}%")
        print(f"  avg latency: {avg_ms:.0f}ms")
        print(f"  p95 latency: {p95_ms:.0f}ms")
        print()


if __name__ == "__main__":
    main()
