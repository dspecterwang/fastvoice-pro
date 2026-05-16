# -*- coding: utf-8 -*-
"""
异步 LLM Worker

继承 v1.5.8 P0-2 翻译异步化的设计模式：
  - 单 worker ThreadPoolExecutor（保证 LLM 推理串行）
  - 主线程 submit 立即返回
  - worker 完成后通过 Qt signal 回主线程
  - 三道防线防止退出乱注入

防线 1：submit 入口检查 _is_shutting_down
防线 2：推理完成时再次检查 _is_shutting_down
防线 3：（在主线程槽函数中检查，由 main.py 实现）
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass
from typing import Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class LLMRequest:
    session_id: int
    raw_text: str
    mode: str


@dataclass
class LLMResult:
    session_id: int
    raw_text: str
    optimized_text: Optional[str]
    success: bool
    reason: str = ""
    elapsed_ms: int = 0


class LLMWorker:
    """
    异步 LLM 后处理 worker

    用法：
        worker = LLMWorker(engine, prompt_builder, safety, on_done, on_failed)
        worker.submit(LLMRequest(session_id=1, raw_text="...", mode="default"))
        # ... 后台跑 ...
        # 完成时调用 on_done(LLMResult) 或 on_failed(LLMResult)
    """

    def __init__(
        self,
        engine,           # LLMEngine
        prompt_builder,   # PromptBuilder
        safety,           # SafetyChecker
        on_done: Callable[[LLMResult], None],
        on_failed: Callable[[LLMResult], None],
        timeout_seconds: float = 3.0,
    ):
        self._engine = engine
        self._prompt_builder = prompt_builder
        self._safety = safety
        self._on_done = on_done
        self._on_failed = on_failed
        self._timeout_seconds = timeout_seconds

        # v1.5.8 P0-2 模式：单 worker 串行
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm-worker")
        self._is_shutting_down = False
        self._inflight_count = 0

    def submit(self, request: LLMRequest) -> bool:
        """
        提交 LLM 推理请求（防线 1：入口检查）

        返回 True 表示已提交，False 表示拒绝。
        """
        if self._is_shutting_down:
            logger.debug("submit rejected: shutting down")
            return False
        if not self._engine.is_loaded:
            logger.warning("submit rejected: LLM not loaded")
            return False

        try:
            self._executor.submit(self._run, request)
            self._inflight_count += 1
            return True
        except RuntimeError as e:
            # executor 已关闭
            logger.warning("submit failed: %s", e)
            return False

    def _run(self, request: LLMRequest):
        """worker 线程内执行（不在主线程）"""
        t0 = time.monotonic()
        result = LLMResult(
            session_id=request.session_id,
            raw_text=request.raw_text,
            optimized_text=None,
            success=False,
        )

        try:
            # 构建 prompt
            built = self._prompt_builder.build(request.mode, request.raw_text)
            if built is None:
                result.reason = "prompt_build_failed"
                self._dispatch(result, ok=False)
                return

            prompt, max_tokens, temperature, stop, system_prompt = built

            # 推理
            output = self._engine.generate(
                prompt=prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                stop=stop,
                timeout_seconds=self._timeout_seconds,
                system_prompt=system_prompt,
            )

            # 防线 2：推理完成时检查退出标志
            if self._is_shutting_down:
                logger.debug("post-generate: shutting down, drop result")
                return

            if output is None or not output.strip():
                result.reason = "llm_no_output"
                self._dispatch(result, ok=False)
                return

            # 安全检查
            is_translate = self._prompt_builder.is_translate_mode(request.mode)
            check = self._safety.check(
                request.raw_text,
                output,
                is_translate_mode=is_translate,
            )

            if not check.passed:
                result.reason = "safety:" + check.reason
                self._dispatch(result, ok=False)
                return

            # 成功
            result.optimized_text = check.cleaned_text or output
            result.success = True
            result.reason = "ok"
            self._dispatch(result, ok=True)

        except Exception as e:
            logger.error("LLM worker exception: %s", e, exc_info=True)
            result.reason = f"exception: {type(e).__name__}"
            self._dispatch(result, ok=False)
        finally:
            result.elapsed_ms = int((time.monotonic() - t0) * 1000)
            self._inflight_count = max(0, self._inflight_count - 1)

    def _dispatch(self, result: LLMResult, ok: bool):
        """回调主线程（实际通过 Qt signal 在主线程槽函数中执行）"""
        if self._is_shutting_down:
            return
        try:
            if ok:
                self._on_done(result)
            else:
                self._on_failed(result)
        except Exception as e:
            logger.error("Dispatch callback failed: %s", e, exc_info=True)

    def shutdown(self, wait: bool = False):
        """
        关闭 worker（继承 v1.5.8 P0-2 模式）

        Args:
            wait: True = 等待 inflight 任务跑完；False = 取消未开始的任务
        """
        self._is_shutting_down = True
        try:
            self._executor.shutdown(wait=wait, cancel_futures=not wait)
            logger.info("LLM worker shutdown (wait=%s)", wait)
        except Exception as e:
            logger.error("LLM worker shutdown failed: %s", e)

    @property
    def is_shutting_down(self) -> bool:
        return self._is_shutting_down

    @property
    def inflight_count(self) -> int:
        return self._inflight_count
