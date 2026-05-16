#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FastVoice Pro v2.0 — 主程序入口

架构：ASR + 1 个本地 LLM
关键设计：
  - 乐观注入（ASR 出结果立即注入，LLM 后台优化后静默替换）
  - 三道防线（继承 v1.5.8 P0-2）
  - LLM 失败自动 fallback（CT-Transformer + 正则 → 原始文字）
"""
from __future__ import annotations

import logging
import sys
import threading
from enum import Enum
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "external" / "CT-Transformer-punctuation"))

from config import (
    APP_NAME,
    APP_NAME_EN,
    VERSION,
    IS_MACOS,
    LOG_FORMAT,
    LOG_DATE_FORMAT,
    LOG_LEVEL,
    get_log_path,
    get_settings,
    get_storage_dir,
)
from core import (
    AudioCapture,
    HotkeyAction,
    HotkeyManager,
    get_asr_engine,
    get_text_injector,
)
from core.asr_worker import ASRWorker
from core.memory_manager import get_memory_manager
from llm import (
    FallbackProcessor,
    LLMWorker,
    LlamaCppEngine,
    ModelManager,
    PromptBuilder,
    SafetyChecker,
)
from llm.llm_worker import LLMRequest, LLMResult
from llm.mode_router import ModeRouter

logger = logging.getLogger(__name__)


# ==================== 状态机 ====================
class AppState(Enum):
    IDLE = "idle"
    VOICE_RECORDING = "voice_recording"
    TAIL_COLLECTING = "tail_collecting"
    ASR_PROCESSING = "asr_processing"
    INJECTED_RAW = "injected_raw"
    LLM_PROCESSING = "llm_processing"


# ==================== 主控制器 ====================
class FastVoiceProController(QObject):
    """主控制器，协调 ASR + LLM + 注入"""

    # Qt signals — worker 完成后回主线程
    _llm_done = pyqtSignal(object)    # LLMResult
    _llm_failed = pyqtSignal(object)  # LLMResult

    def __init__(self, app: QApplication):
        super().__init__()
        self._app = app
        self._settings = get_settings()
        self._state = AppState.IDLE
        self._state_lock = threading.RLock()

        self._is_shutting_down = False
        self._current_session_id = 0
        self._last_raw_text = ""
        self._last_raw_length = 0
        self._user_activity_baseline = 0

        # 初始化各模块
        self._init_core()
        self._init_llm()
        self._init_hotkey()
        self._wire_signals()

        logger.info("FastVoice Pro %s ready", VERSION)

    # ----- 初始化 -----

    def _init_core(self):
        """初始化 ASR / 注入 / 录音（继承 v1.5.8）"""
        self._audio = AudioCapture()
        self._asr = get_asr_engine()
        self._asr_worker = ASRWorker(self._asr)
        self._injector = get_text_injector()
        self._memory_manager = get_memory_manager()

    def _init_llm(self):
        """初始化 LLM 链路"""
        models_dir = PROJECT_ROOT / "models" / "llm"
        modes_dir = PROJECT_ROOT / "llm" / "modes"

        self._model_manager = ModelManager(models_dir)
        self._prompt_builder = PromptBuilder(modes_dir)
        self._mode_router = ModeRouter(self._prompt_builder)
        self._safety = SafetyChecker()
        self._llm_engine = LlamaCppEngine()

        # CT-Transformer fallback（懒加载）
        try:
            from core.punctuation_restorer import get_punctuation_restorer
            self._fallback = FallbackProcessor(
                punctuation_restorer=get_punctuation_restorer()
            )
        except Exception as e:
            logger.warning("CT-Transformer unavailable, fallback degraded: %s", e)
            self._fallback = FallbackProcessor(punctuation_restorer=None)

        # LLM Worker（lazy 启动）
        self._llm_worker: Optional[LLMWorker] = None

        # 当前 Mode（用户可覆盖）
        self._current_mode_override: Optional[str] = None

    def _init_hotkey(self):
        """初始化全局快捷键监听（继承 v1.5.8）"""
        self._hotkey_manager = HotkeyManager(
            on_voice_press=self._on_voice_press,
            on_voice_release=self._on_voice_release,
            on_translate_press=lambda: None,  # v2.0 翻译走 Mode 系统
            on_translate_release=lambda: None,
        )

    def _wire_signals(self):
        """连接 Qt signals"""
        self._llm_done.connect(self._on_llm_done_main_thread)
        self._llm_failed.connect(self._on_llm_failed_main_thread)

    # ----- 状态机 -----

    def _transition(self, from_state: AppState, to_state: AppState) -> bool:
        with self._state_lock:
            if self._state != from_state:
                logger.warning(
                    "Invalid transition: %s → %s (current=%s)",
                    from_state.value, to_state.value, self._state.value,
                )
                return False
            self._state = to_state
            logger.debug("State: %s → %s", from_state.value, to_state.value)
            return True

    def _force_idle(self):
        with self._state_lock:
            old = self._state
            self._state = AppState.IDLE
            if old != AppState.IDLE:
                logger.info("Force IDLE from %s", old.value)

    # ----- 快捷键回调（沿用 v1.5.8 流程）-----

    def _on_voice_press(self):
        if self._is_shutting_down:
            return
        if self._state != AppState.IDLE:
            logger.debug("voice_press ignored: state=%s", self._state.value)
            return
        if not self._transition(AppState.IDLE, AppState.VOICE_RECORDING):
            return
        self._current_session_id += 1
        self._audio.start_recording()

    def _on_voice_release(self):
        if self._is_shutting_down:
            return
        if self._state != AppState.VOICE_RECORDING:
            return
        if not self._transition(AppState.VOICE_RECORDING, AppState.TAIL_COLLECTING):
            return

        # 200ms 尾音收集（v1.2.1 引入）
        QTimer.singleShot(200, self._finalize_recording)

    def _finalize_recording(self):
        if self._is_shutting_down:
            return
        if self._state != AppState.TAIL_COLLECTING:
            return

        audio_bytes = self._audio.stop_recording()
        if not audio_bytes:
            self._force_idle()
            return

        if not self._transition(AppState.TAIL_COLLECTING, AppState.ASR_PROCESSING):
            return

        session_id = self._current_session_id
        self._asr_worker.submit(
            audio_bytes,
            on_done=lambda text: self._on_asr_done(session_id, text),
            on_failed=lambda reason: self._on_asr_failed(session_id, reason),
        )

    # ----- ASR 完成 → 乐观注入 → LLM -----

    def _on_asr_done(self, session_id: int, raw_text: str):
        if self._is_shutting_down:
            return
        if session_id != self._current_session_id:
            logger.debug("stale ASR result for session %d", session_id)
            return
        if not raw_text or not raw_text.strip():
            self._force_idle()
            return

        # 乐观注入：立即把原始文字打到光标
        self._last_raw_text = raw_text
        self._last_raw_length = len(raw_text)
        try:
            self._injector.inject(raw_text)
        except Exception as e:
            logger.error("inject failed: %s", e)
            self._force_idle()
            return

        if not self._transition(AppState.ASR_PROCESSING, AppState.INJECTED_RAW):
            return

        # 提交 LLM 后台优化（如果启用）
        if not self._llm_enabled():
            self._force_idle()
            return

        mode = self._mode_router.get_active_mode(self._current_mode_override)
        success = self._submit_llm(session_id, raw_text, mode)
        if success:
            self._transition(AppState.INJECTED_RAW, AppState.LLM_PROCESSING)
            # 记录用户活动基线（用于检测用户是否开始打字）
            self._user_activity_baseline = self._get_keyboard_activity_count()
        else:
            self._force_idle()

    def _on_asr_failed(self, session_id: int, reason: str):
        if session_id != self._current_session_id:
            return
        logger.warning("ASR failed: %s", reason)
        self._force_idle()

    # ----- LLM 链路 -----

    def _llm_enabled(self) -> bool:
        return getattr(self._settings, "llm_enabled", True) and self._llm_worker is not None

    def _ensure_llm_loaded(self) -> bool:
        """懒加载 LLM 模型 + 启动 worker"""
        if self._llm_worker is not None:
            return True
        if self._is_shutting_down:
            return False

        # 选模型：用户配置的优先；否则取 models/llm/ 下第一个 .gguf
        configured_path = getattr(self._settings, "llm_model_path", None)
        if configured_path and Path(configured_path).exists():
            model_path = configured_path
        else:
            local_models = self._model_manager.list_local()
            if not local_models:
                logger.warning("No LLM model found, AI enhancement disabled")
                return False
            model_path = str(local_models[0])

        if not self._llm_engine.load(model_path):
            logger.error("LLM load failed, AI enhancement disabled")
            return False

        self._llm_worker = LLMWorker(
            engine=self._llm_engine,
            prompt_builder=self._prompt_builder,
            safety=self._safety,
            on_done=lambda r: self._llm_done.emit(r),
            on_failed=lambda r: self._llm_failed.emit(r),
            timeout_seconds=3.0,
        )
        return True

    def _submit_llm(self, session_id: int, raw_text: str, mode: str) -> bool:
        if not self._ensure_llm_loaded():
            return False
        return self._llm_worker.submit(LLMRequest(
            session_id=session_id,
            raw_text=raw_text,
            mode=mode,
        ))

    # ----- LLM 完成回调（主线程，防线 3）-----

    @pyqtSlot(object)
    def _on_llm_done_main_thread(self, result: LLMResult):
        # 防线 3：主线程槽函数检查
        if self._is_shutting_down:
            return
        if result.session_id != self._current_session_id:
            logger.debug("stale LLM result session=%d", result.session_id)
            return

        # 用户已经开始打字 → 不替换
        if self._get_keyboard_activity_count() > self._user_activity_baseline:
            logger.info("User started typing during LLM, skip replacement")
            self._force_idle()
            return

        if result.optimized_text and result.optimized_text != self._last_raw_text:
            try:
                self._injector.replace_last_injection(
                    old_length=self._last_raw_length,
                    new_text=result.optimized_text,
                )
                logger.info(
                    "LLM replaced (%d→%d chars, %dms)",
                    self._last_raw_length,
                    len(result.optimized_text),
                    result.elapsed_ms,
                )
            except Exception as e:
                logger.error("replace failed: %s", e)

        self._force_idle()

    @pyqtSlot(object)
    def _on_llm_failed_main_thread(self, result: LLMResult):
        if self._is_shutting_down:
            return
        if result.session_id != self._current_session_id:
            return

        logger.info("LLM failed (%s), trying fallback", result.reason)

        if self._get_keyboard_activity_count() > self._user_activity_baseline:
            self._force_idle()
            return

        # CT-Transformer 兜底
        try:
            fallback_text = self._fallback.process(self._last_raw_text)
            if fallback_text and fallback_text != self._last_raw_text:
                self._injector.replace_last_injection(
                    old_length=self._last_raw_length,
                    new_text=fallback_text,
                )
                logger.info("Fallback applied")
        except Exception as e:
            logger.error("fallback failed: %s", e)

        self._force_idle()

    # ----- 工具方法 -----

    def _get_keyboard_activity_count(self) -> int:
        """获取键盘活动计数（用于检测用户是否在打字）"""
        try:
            return self._hotkey_manager.get_activity_count()
        except AttributeError:
            return 0

    # ----- 生命周期 -----

    def start(self):
        self._hotkey_manager.start()
        # LLM 懒加载（后台预热第一次会比较慢）
        threading.Thread(
            target=self._ensure_llm_loaded,
            name="llm-preload",
            daemon=True,
        ).start()

    def shutdown(self):
        """继承 v1.5.8 的资源释放顺序"""
        if self._is_shutting_down:
            return
        self._is_shutting_down = True
        logger.info("Shutting down...")

        try:
            self._hotkey_manager.stop()
        except Exception as e:
            logger.error("hotkey stop: %s", e)

        try:
            self._audio.stop()
        except Exception as e:
            logger.error("audio stop: %s", e)

        try:
            self._asr_worker.shutdown(wait=False)
        except Exception as e:
            logger.error("asr_worker shutdown: %s", e)

        try:
            if self._llm_worker is not None:
                self._llm_worker.shutdown(wait=False)
        except Exception as e:
            logger.error("llm_worker shutdown: %s", e)

        try:
            self._llm_engine.unload()
        except Exception as e:
            logger.error("llm_engine unload: %s", e)

        try:
            self._injector.cleanup()
        except Exception as e:
            logger.error("injector cleanup: %s", e)

        logger.info("Shutdown complete")


# ==================== 单实例检查 ====================
_PID_FILE = get_storage_dir() / f".{APP_NAME_EN.lower()}-pro.pid"


def is_already_running() -> bool:
    import os
    try:
        if _PID_FILE.exists():
            pid = int(_PID_FILE.read_text().strip())
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                _PID_FILE.unlink(missing_ok=True)
        return False
    except Exception:
        return False


def write_pid_file():
    import os
    _PID_FILE.write_text(str(os.getpid()))


# ==================== 入口 ====================
def setup_logging():
    log_path = get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=LOG_LEVEL,
        format=LOG_FORMAT,
        datefmt=LOG_DATE_FORMAT,
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def main():
    setup_logging()
    logger.info("=== FastVoice Pro %s starting ===", VERSION)

    if is_already_running():
        logger.warning("Another instance is running, exit")
        sys.exit(0)
    write_pid_file()

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    controller = FastVoiceProController(app)
    controller.start()

    # 退出钩子（继承 v1.5.8）
    app.aboutToQuit.connect(controller.shutdown)

    try:
        sys.exit(app.exec())
    finally:
        try:
            _PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
