# -*- coding: utf-8 -*-
"""
LLM 推理引擎抽象层

接口化设计，支持未来切换不同后端：
  - LlamaCppEngine（默认，llama-cpp-python + Metal）
  - MLXEngine（未来可加）
  - OllamaEngine（高级用户调用本地 Ollama）

约束：
  - load() 失败必须返回 False，不抛异常（由调用方决定降级）
  - generate() 必须支持 stop tokens 截断
  - unload() 必须释放显存/内存（M5 上 LLM 占 1.5GB+）
"""
from __future__ import annotations

import logging
import re
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


class LLMEngine(ABC):
    """LLM 推理引擎抽象基类"""

    def __init__(self):
        self._loaded = False
        self._model_path: Optional[str] = None
        self._load_time_ms: int = 0

    @abstractmethod
    def load(self, model_path: str, n_ctx: int = 2048, n_gpu_layers: int = -1) -> bool:
        """加载模型。失败返回 False，不抛异常。"""
        ...

    @abstractmethod
    def generate(
        self,
        prompt: str,
        max_tokens: int = 200,
        temperature: float = 0.1,
        stop: Optional[List[str]] = None,
        timeout_seconds: float = 3.0,
        system_prompt: Optional[str] = None,
    ) -> Optional[str]:
        """
        生成文本。超时/失败返回 None。

        如果 system_prompt 提供，使用 chat 接口（推荐 Qwen3 用 chat 接口 + /no_think）；
        否则使用 raw completion。
        """
        ...

    @abstractmethod
    def unload(self) -> None:
        """卸载模型，释放内存。"""
        ...

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def model_path(self) -> Optional[str]:
        return self._model_path


class LlamaCppEngine(LLMEngine):
    """
    llama-cpp-python 实现（默认引擎）

    M5 优化：
      - n_gpu_layers=-1 → 全部 layer 卸载到 Metal GPU
      - n_ctx=2048 → 平衡内存与上下文长度
      - verbose=False → 减少日志噪音
    """

    def __init__(self):
        super().__init__()
        self._llama = None  # type: ignore

    def load(self, model_path: str, n_ctx: int = 2048, n_gpu_layers: int = -1) -> bool:
        if self._loaded:
            logger.warning("LlamaCppEngine already loaded, skip")
            return True

        path = Path(model_path)
        if not path.exists():
            logger.error("LLM model not found: %s", model_path)
            return False

        try:
            from llama_cpp import Llama
        except ImportError as e:
            logger.error("llama-cpp-python not installed: %s", e)
            return False

        try:
            t0 = time.monotonic()
            self._llama = Llama(
                model_path=str(path),
                n_ctx=n_ctx,
                n_gpu_layers=n_gpu_layers,
                verbose=False,
                logits_all=False,
            )
            self._load_time_ms = int((time.monotonic() - t0) * 1000)
            self._loaded = True
            self._model_path = str(path)
            logger.info(
                "LLM loaded: %s (%.1fMB, %dms)",
                path.name,
                path.stat().st_size / 1024 / 1024,
                self._load_time_ms,
            )
            return True
        except Exception as e:
            logger.error("LlamaCppEngine load failed: %s", e, exc_info=True)
            self._llama = None
            return False

    _THINK_RE = re.compile(r'<think>.*?</think>', re.DOTALL)

    def generate(
        self,
        prompt: str,
        max_tokens: int = 200,
        temperature: float = 0.1,
        stop: Optional[List[str]] = None,
        timeout_seconds: float = 3.0,
        system_prompt: Optional[str] = None,
    ) -> Optional[str]:
        if not self._loaded or self._llama is None:
            logger.error("generate() called but LLM not loaded")
            return None

        if stop is None:
            # 用 "\n\n" 而非单 "\n"，因为 Qwen3 输出 <think>\n\n</think>\n\n答案 含单换行
            stop = ["\n\n\n", "原文：", "Input:", "Chinese:", "English:", "###"]

        try:
            t0 = time.monotonic()

            if system_prompt is not None:
                # chat 接口（Qwen3 必须）
                # /no_think 必须放在 user 消息开头才生效（实测，不是 system）
                user_content = "/no_think\n" + prompt if "/no_think" not in prompt else prompt
                messages = [
                    {"role": "system", "content": system_prompt.replace("/no_think ", "").replace("/no_think", "")},
                    {"role": "user", "content": user_content},
                ]
                output = self._llama.create_chat_completion(
                    messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    stop=stop,
                    repeat_penalty=1.2,
                    top_p=0.9,
                    top_k=40,
                )
                text = output["choices"][0]["message"]["content"]
            else:
                # raw completion（兼容老 prompt）
                output = self._llama(
                    prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    stop=stop,
                    echo=False,
                    repeat_penalty=1.2,
                    top_p=0.9,
                    top_k=40,
                )
                text = output["choices"][0]["text"]

            elapsed = time.monotonic() - t0

            # 过滤 Qwen3 的 <think> 块（如果 /no_think 没生效兜底）
            text = self._THINK_RE.sub('', text or '').strip()

            if elapsed > timeout_seconds:
                logger.warning(
                    "LLM generate took %.2fs (>%.1fs limit)",
                    elapsed,
                    timeout_seconds,
                )

            logger.debug(
                "LLM gen: in=%d chars, out=%d chars, %dms",
                len(prompt),
                len(text),
                int(elapsed * 1000),
            )
            return text
        except Exception as e:
            logger.error("LLM generate failed: %s", e, exc_info=True)
            return None

    def unload(self) -> None:
        if not self._loaded:
            return
        try:
            if self._llama is not None:
                del self._llama
                self._llama = None
            import gc
            gc.collect()
            self._loaded = False
            self._model_path = None
            logger.info("LLM unloaded")
        except Exception as e:
            logger.error("LLM unload failed: %s", e)
