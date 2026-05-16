# llm/__init__.py
# FastVoice Pro v2.0 — 本地 LLM 后处理模块
#
# 架构：
#   ASR → llm_worker (异步) → safety check → fallback or replace
#
# 关键设计（继承 v1.5.8 P0-2 教训）：
#   - 单 worker ThreadPoolExecutor，主线程不阻塞
#   - Qt signal 回主线程（线程安全的 GUI 更新）
#   - 三道防线防退出乱注入
#   - 硬超时 + 输出合理性检查 + fallback

from .llm_engine import LLMEngine, LlamaCppEngine
from .llm_worker import LLMWorker
from .model_manager import ModelManager
from .prompt_builder import PromptBuilder
from .safety import SafetyChecker
from .fallback import FallbackProcessor

__all__ = [
    "LLMEngine",
    "LlamaCppEngine",
    "LLMWorker",
    "ModelManager",
    "PromptBuilder",
    "SafetyChecker",
    "FallbackProcessor",
]
