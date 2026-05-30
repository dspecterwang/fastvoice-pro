#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FastVoice Pro v2.0.1 — 主程序

架构：ASR (SenseVoice) + 1 个本地 LLM (Qwen3-1.7B)
两个模型，零拼装。

设计原则：
  - LLM 失败 → 注入 ASR 原文（不再用 CT-Transformer / 正则做加工）
  - 翻译走 LLM 一步到位（zh2en/en2zh Mode），不再调 MarianMT
  - 复用 v1.5.8 的稳定模块（hotkey_manager / audio_capture / asr_worker / text_injector_macos）
  - 严格使用 v1.5.8 真实 API，不发明方法
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

from config import (
    APP_NAME,
    APP_NAME_EN,
    DEFAULT_TEXT_OPTIMIZE,
    IS_MACOS,
    LOG_DATE_FORMAT,
    LOG_FORMAT,
    LOG_LEVEL,
    VERSION,
    get_log_path,
    get_settings,
    get_storage_dir,
)
from core.audio_capture import AudioCapture, _is_portaudio_unhealthy
from core.asr_engine import get_asr_engine
from core.asr_worker import ASRWorker
from core.hotkey_manager import HotkeyAction, HotkeyManager
from core.memory_manager import get_memory_manager
from core.text_injector import get_text_injector
from core.session import Session, SessionState, new_session
from core import notifier
from ui.overlay_window import VoiceOverlay
from core import restart_guard
from llm.llm_engine import LlamaCppEngine
from llm.prompt_builder import PromptBuilder
from llm.safety import SafetyChecker

# 日志
def setup_logging():
    log_path = get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(log_path, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT))
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT))
    root = logging.getLogger()
    root.setLevel(getattr(logging, LOG_LEVEL))
    root.handlers.clear()
    root.addHandler(fh)
    root.addHandler(sh)


setup_logging()
logger = logging.getLogger(__name__)


class AppState(Enum):
    IDLE = "idle"
    VOICE_RECORDING = "voice_recording"
    TRANSLATE_RECORDING = "translate_recording"
    FINALIZING = "finalizing"


# ==================== 单实例 ====================
_PID_FILE = get_storage_dir() / f".{APP_NAME_EN.lower()}.pid"


def is_already_running() -> bool:
    import os
    try:
        if _PID_FILE.exists():
            with open(_PID_FILE) as f:
                pid_str = f.read().strip()
                if pid_str:
                    try:
                        pid = int(pid_str)
                        os.kill(pid, 0)
                        return True
                    except OSError:
                        _PID_FILE.unlink(missing_ok=True)
        return False
    except Exception:
        return False


def write_pid_file():
    import os
    _PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    _PID_FILE.write_text(str(os.getpid()))


def remove_pid_file():
    _PID_FILE.unlink(missing_ok=True)


# ==================== 主应用 ====================
class FastVoiceProApp(QObject):
    """
    FastVoice Pro 主应用 — 纯 ASR + LLM 架构

    数据流（语音输入 / 翻译 共用）：
        快捷键按下 → AudioCapture.start_recording()
        快捷键松开 → AudioCapture.stop_recording() → bytes
        bytes → ASRWorker.process_audio() → on_result(text) → 主线程 signal
        主线程槽：根据 _current_translate 选 Mode (default / translate_zh2en / translate_en2zh)
        提交 LLM ThreadPool → 完成时 signal 回主线程 → injector.inject()
        LLM 失败 → 注入 ASR 原文兜底
    """

    _asr_result_signal = pyqtSignal(str)
    _asr_error_signal = pyqtSignal()
    _llm_done_signal = pyqtSignal(int, str, str)     # session_id, ascii_text, optimized
    _llm_failed_signal = pyqtSignal(int, str, str)   # session_id, raw_text, reason
    # Layer 3 (bugfix-mic-stuck-2026-05-19): callback 线程 abort → 主线程
    _audio_abort_signal = pyqtSignal(int, str)       # session_id, reason
    # v2.1: 录音超时自动停止 → 主线程 finalize
    _auto_stop_signal = pyqtSignal(int, bytes, bool) # session_id, audio_data, translate

    def __init__(self):
        super().__init__()
        self.settings = get_settings()

        # 关闭标志（继承 v1.5.8 P0-2 三道防线）
        self._is_shutting_down = False
        self._shutdown_lock = threading.Lock()

        # 单 worker LLM 线程池
        self._llm_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="LLMWorker")
        self._save_audio_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SaveAudio")

        # signal 接线
        self._asr_result_signal.connect(self._on_asr_result_main)
        self._asr_error_signal.connect(self._return_to_idle)
        self._llm_done_signal.connect(self._on_llm_done_main)
        self._llm_failed_signal.connect(self._on_llm_failed_main)
        self._audio_abort_signal.connect(self._on_audio_abort_main)
        self._auto_stop_signal.connect(self._on_auto_stop_main)

        # 状态机
        self._state = AppState.IDLE
        self._state_lock = threading.RLock()
        self._current_translate = False  # 当前会话是不是翻译
        self._session_id = 0

        # ----- 核心模块 -----
        self.hotkey_manager = HotkeyManager()
        self.audio_capture = None  # 录音时按需创建（沿用 v1.5.8 风格）
        self.asr_engine = get_asr_engine()
        self.text_injector = get_text_injector(method=self.settings.injection_method)
        self.memory_manager = get_memory_manager()

        self.asr_worker = ASRWorker(
            on_result=self._on_asr_result_worker,
            on_error=self._on_asr_error_worker,
        )

        # ----- LLM 模块（懒加载模型）-----
        self._llm_engine = LlamaCppEngine()
        self._llm_prompt_builder = PromptBuilder(PROJECT_ROOT / "llm" / "modes")
        self._llm_safety = SafetyChecker()
        self._llm_load_attempted = False
        self._llm_available = False  # ensure_loaded 后填

        # 端到端 trace
        self._trace = {"press": None, "asr_in": None, "asr_done": None, "inject_done": None}
        self._last_recognized_text = ""

        # bugfix-mic-stuck-2026-05-19: 当前 session 对象（与 _session_id 一一对应）
        self._current_session: Optional[Session] = None

        self.settings_window = None

        # v2.1: 语音输入浮窗
        self._voice_overlay = VoiceOverlay()

        logger.info(f"{APP_NAME} v{VERSION} 初始化完成")

    # ----- 状态机 -----

    def _transition_state(self, new_state: AppState) -> bool:
        with self._state_lock:
            old = self._state
            # 简化合法性检查：任何状态都可回 IDLE / FINALIZING
            valid = (
                (old == AppState.IDLE and new_state in (AppState.VOICE_RECORDING, AppState.TRANSLATE_RECORDING))
                or (old in (AppState.VOICE_RECORDING, AppState.TRANSLATE_RECORDING) and new_state == AppState.FINALIZING)
                or (new_state == AppState.IDLE)
                or (new_state == AppState.FINALIZING and old == AppState.IDLE)  # 兜底场景
            )
            if not valid:
                logger.warning(f"非法状态转换: {old.value} → {new_state.value}")
                return False
            self._state = new_state
            logger.debug(f"State: {old.value} → {new_state.value}")
            return True

    def _force_idle(self):
        with self._state_lock:
            old = self._state
            self._state = AppState.IDLE
            self._current_translate = False
            if old != AppState.IDLE:
                logger.info(f"force IDLE from {old.value}")
                # v2.1: 确保浮窗在异常情况下也被隐藏
                self._voice_overlay.hide_overlay()

    def _return_to_idle(self):
        self._force_idle()

    # ----- 启动 / 关闭 -----

    def start(self) -> bool:
        # 1. 启动 ASR Worker + 预热
        if not self.asr_worker.start():
            logger.error("ASRWorker 启动失败")
            return False
        self.asr_worker.warmup()

        # bugfix-mic-stuck-2026-05-19: 预热音频流
        # 之前 AudioCapture.warmup() 方法存在但没人调，首次按键时 PortAudio 冷启动
        # 100-300ms，导致用户开头说话前段被吞掉。这里启动时跑一次空流让设备唤醒。
        try:
            warmup_capture = AudioCapture()
            ok = warmup_capture.warmup()
            logger.info(f"🔥 AudioCapture warmup: {'OK' if ok else 'FAIL（不阻塞启动）'}")
        except Exception as e:
            logger.warning(f"AudioCapture warmup 异常（不阻塞启动）: {e}")

        # 2. 注册快捷键回调
        self.hotkey_manager.register_callback(HotkeyAction.VOICE_INPUT_PRESS, self._on_voice_press)
        self.hotkey_manager.register_callback(HotkeyAction.VOICE_INPUT_RELEASE, self._on_voice_release)
        self.hotkey_manager.register_callback(HotkeyAction.QUICK_TRANSLATE_PRESS, self._on_translate_press)
        self.hotkey_manager.register_callback(HotkeyAction.QUICK_TRANSLATE_RELEASE, self._on_translate_release)

        # 3. 启动快捷键监听
        voice_hotkey = self.settings.voice_input_hotkey
        translate_hotkey = self.settings.quick_translate_hotkey
        voice_mode = self.settings.voice_input_mode
        translate_mode = self.settings.translate_mode

        if not self.hotkey_manager.start(
            voice_hotkey, translate_hotkey,
            voice_mode=voice_mode, translate_mode=translate_mode,
        ):
            logger.error("快捷键监听启动失败")
            return False

        logger.info(f"快捷键监听已启动: voice={voice_hotkey}({voice_mode}), translate={translate_hotkey}({translate_mode})")

        # 4. 后台预加载 LLM
        threading.Thread(target=self._ensure_llm_loaded, name="llm-preload", daemon=True).start()

        return True

    def shutdown(self):
        logger.info("=" * 60)
        logger.info(f"🚪 [shutdown] 开始关闭 {APP_NAME}")
        logger.info("=" * 60)

        # v2.1: 隐藏浮窗
        self._voice_overlay.hide_overlay()

        with self._shutdown_lock:
            self._is_shutting_down = True

        # 立即清理注入器（防退出乱注入，v1.5.1 教训）
        try:
            if self.text_injector and hasattr(self.text_injector, '_macos_injector') and self.text_injector._macos_injector:
                self.text_injector._macos_injector.cleanup()
        except Exception as e:
            logger.error(f"injector cleanup 1: {e}")

        # 停快捷键
        try:
            self.hotkey_manager.stop()
        except Exception as e:
            logger.error(f"hotkey stop: {e}")

        # 停 ASR
        try:
            self.asr_worker.stop()
            if hasattr(self.asr_worker, 'wait_until_stopped'):
                self.asr_worker.wait_until_stopped(timeout=5.0)
        except Exception as e:
            logger.error(f"asr stop: {e}")

        # 停 LLM executor（v1.5.8 P0-2 模式）
        try:
            self._llm_executor.shutdown(wait=True, cancel_futures=True)
        except TypeError:
            self._llm_executor.shutdown(wait=True)
        except Exception as e:
            logger.error(f"llm executor: {e}")

        # 停 save_audio executor
        try:
            self._save_audio_executor.shutdown(wait=True)
        except Exception as e:
            logger.error(f"save_audio executor: {e}")

        # 卸载 LLM 模型
        try:
            self._llm_engine.unload()
        except Exception as e:
            logger.error(f"llm unload: {e}")

        # 注入器最终 cleanup
        try:
            if self.text_injector:
                self.text_injector.cleanup()
        except Exception as e:
            logger.error(f"injector cleanup 2: {e}")

        logger.info("✓ [shutdown] 完成")

    # ----- 快捷键回调 -----

    def _on_voice_press(self):
        self._handle_press(translate=False)

    def _on_voice_release(self):
        self._handle_release(translate=False)

    def _on_translate_press(self):
        self._handle_press(translate=True)

    def _on_translate_release(self):
        self._handle_release(translate=True)

    def _handle_press(self, translate: bool):
        if self._is_shutting_down:
            return
        with self._state_lock:
            if self._state != AppState.IDLE:
                logger.debug(f"press ignored: state={self._state.value}")
                return

        new_state = AppState.TRANSLATE_RECORDING if translate else AppState.VOICE_RECORDING
        if not self._transition_state(new_state):
            return

        self._current_translate = translate
        self._session_id += 1
        self._trace = {"press": time.perf_counter(), "asr_in": None, "asr_done": None, "inject_done": None}

        # bugfix-mic-stuck-2026-05-19: 新建 Session 对象
        self._current_session = new_session()
        self._current_session.transition(SessionState.RECORDING)
        sid = self._session_id  # capture for closure

        try:
            self.asr_worker.start_session()
            sid = self._session_id
            is_trans = translate
            self.audio_capture = AudioCapture(
                sample_rate=self.settings.sample_rate,
                vad_threshold=self.settings.vad_threshold,
                device=self.settings.microphone_device or None,
                on_auto_stop=lambda data: self._auto_stop_signal.emit(sid, data, is_trans),
            )
            # Layer 3: 注册 abort callback（callback 线程触发 → emit signal 到主线程）
            self.audio_capture.set_abort_callback(
                lambda reason, _sid=sid: self._audio_abort_signal.emit(_sid, reason)
            )
            ok = self.audio_capture.start_recording()
            if not ok:
                logger.error("start_recording 失败")
                if self._current_session:
                    self._current_session.transition(SessionState.ABORTED, reason="start_failed")
                # Pro v2.0.6: PortAudio 已死锁就触发自重启，进程内救不回来
                unhealthy, reason = _is_portaudio_unhealthy()
                if unhealthy:
                    logger.error(f"🚨 [v2.0.6] PortAudio unhealthy ({reason}) → 触发自重启")
                    self._force_idle()
                    restart_guard.schedule_restart(
                        reason=f"portaudio_{reason}",
                        pid_file_path=_PID_FILE,
                    )
                    return
                notifier.notify("FastVoice Pro", "麦克风启动失败，请重试")
                self._force_idle()
                return
            logger.info(f"🎙 录音开始 (translate={translate}, session={sid})")
            # v2.1: 语音输入浮窗（可开关）
            if self.overlay_enabled:
                self._voice_overlay.show_animated()
        except Exception as e:
            logger.error(f"开始录音异常: {e}", exc_info=True)
            if self._current_session:
                self._current_session.transition(SessionState.ABORTED, reason=f"exception:{type(e).__name__}")
            notifier.notify("FastVoice Pro", "录音异常，请重试")
            self._force_idle()

    def _handle_release(self, translate: bool):
        if self._is_shutting_down:
            return

        with self._state_lock:
            expected = AppState.TRANSLATE_RECORDING if translate else AppState.VOICE_RECORDING
            if self._state != expected:
                logger.debug(f"release ignored: expected {expected.value}, got {self._state.value}")
                return

        if not self._transition_state(AppState.FINALIZING):
            return

        # v2.1: 隐藏语音输入浮窗
        self._voice_overlay.hide_overlay()

        # bugfix-mic-stuck-2026-05-19: Session 转 FINALIZING
        if self._current_session:
            self._current_session.transition(SessionState.FINALIZING)

        try:
            audio_data = self.audio_capture.stop_recording() if self.audio_capture else None
            self.audio_capture = None

            if not audio_data:
                logger.info("无音频数据，回到 IDLE")
                if self._current_session:
                    self._current_session.transition(SessionState.ABORTED, reason="empty_audio")
                notifier.notify("FastVoice Pro", "未采到音频，请重试")
                self._force_idle()
                return

            self._trace["asr_in"] = time.perf_counter()
            logger.info(f"🛑 录音结束: {len(audio_data)} bytes，提交 ASR")
            self.asr_worker.process_audio(audio_data)
        except Exception as e:
            logger.error(f"finalize_recording 异常: {e}", exc_info=True)
            if self._current_session:
                self._current_session.transition(SessionState.ABORTED, reason=f"exception:{type(e).__name__}")
            notifier.notify("FastVoice Pro", "录音结束异常，请重试")
            self._force_idle()

    # ----- ASR 回调（worker 线程）-----

    def _on_asr_result_worker(self, text: str):
        """ASR Worker 线程回调，emit signal 到主线程"""
        try:
            with self._shutdown_lock:
                if self._is_shutting_down:
                    return
            if not text:
                self._asr_error_signal.emit()
                return
            self._asr_result_signal.emit(text)
        except Exception as e:
            logger.error(f"ASR 回调异常: {e}", exc_info=True)
            self._asr_error_signal.emit()

    def _on_asr_error_worker(self, e: Exception):
        logger.error(f"ASR 错误: {e}")
        self._asr_error_signal.emit()

    # ----- ASR 主线程槽（防线 1）-----

    def _on_asr_result_main(self, text: str):
        with self._shutdown_lock:
            if self._is_shutting_down:
                return

        if self._trace.get("press") is not None:
            self._trace["asr_done"] = time.perf_counter()

        logger.info(f"📥 ASR 结果: '{text}' (translate={self._current_translate})")
        self._last_recognized_text = text

        # bugfix-mic-stuck-2026-05-19: Session 转 ASR_DONE
        if self._current_session:
            self._current_session.text = text
            self._current_session.transition(SessionState.ASR_DONE)

        # 选 Mode
        if self._current_translate:
            mode = self._select_translate_mode(text)
        else:
            mode = "default"

        # 提交 LLM
        session_id = self._session_id
        try:
            self._llm_executor.submit(self._run_llm, session_id, text, mode)
        except RuntimeError as e:
            # executor 已关闭
            logger.warning(f"LLM submit 失败 ({e})，注入原文")
            self._inject_and_idle(text)

    def _select_translate_mode(self, text: str) -> str:
        """使用用户设置的翻译方向，不再启发式猜测"""
        direction = self.settings.translate_direction
        return f"translate_{direction}"

    # ----- LLM worker 线程 -----

    def _run_llm(self, session_id: int, raw_text: str, mode: str):
        """在 LLM 线程中执行（防线 2）"""
        with self._shutdown_lock:
            if self._is_shutting_down:
                return

        if session_id != self._session_id:
            logger.debug(f"stale LLM task session={session_id}")
            return

        if not self._ensure_llm_loaded():
            self._llm_failed_signal.emit(session_id, raw_text, "llm_unavailable")
            return

        try:
            built = self._llm_prompt_builder.build(mode, raw_text, text_optimize=self.text_optimize_enabled)
            if built is None:
                self._llm_failed_signal.emit(session_id, raw_text, "prompt_build_failed")
                return
            prompt, max_tokens, temperature, stop, system_prompt = built

            output = self._llm_engine.generate(
                prompt=prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                stop=stop,
                timeout_seconds=3.0,
                system_prompt=system_prompt,
            )

            with self._shutdown_lock:
                if self._is_shutting_down:
                    return

            if not output or not output.strip():
                self._llm_failed_signal.emit(session_id, raw_text, "llm_empty")
                return

            is_translate = mode.startswith("translate_")
            check = self._llm_safety.check(raw_text, output, is_translate_mode=is_translate)
            if not check.passed:
                self._llm_failed_signal.emit(session_id, raw_text, f"safety:{check.reason}")
                return

            optimized = check.cleaned_text or output
            self._llm_done_signal.emit(session_id, raw_text, optimized)
        except Exception as e:
            logger.error(f"LLM 推理异常: {e}", exc_info=True)
            self._llm_failed_signal.emit(session_id, raw_text, f"exception:{type(e).__name__}")

    # ----- LLM 完成主线程槽（防线 3）-----

    def _on_llm_done_main(self, session_id: int, raw_text: str, optimized: str):
        with self._shutdown_lock:
            if self._is_shutting_down:
                return
        if session_id != self._session_id:
            logger.debug(f"stale LLM done session={session_id}")
            return
        logger.info(f"✅ LLM 输出: '{optimized}'")
        self._inject_and_idle(optimized)

    def _on_llm_failed_main(self, session_id: int, raw_text: str, reason: str):
        with self._shutdown_lock:
            if self._is_shutting_down:
                return
        if session_id != self._session_id:
            return
        logger.warning(f"⚠ LLM 失败 ({reason})，注入 ASR 原文")
        self._inject_and_idle(raw_text)

    def _inject_and_idle(self, text: str):
        # bugfix-mic-stuck-2026-05-19: 走 Session 幂等闸
        try:
            ok = self.text_injector.inject_for_session(self._current_session, text)
            if not ok:
                logger.warning("⚠ inject_for_session 闸拒绝，不重复注入")
            elif self._trace.get("press") is not None:
                self._trace["inject_done"] = time.perf_counter()
                self._log_trace()
        except Exception as e:
            logger.error(f"inject 失败: {e}")
            if self._current_session:
                self._current_session.transition(SessionState.ABORTED, reason="inject_exception")
        self._force_idle()

    def _on_audio_abort_main(self, session_id: int, reason: str):
        """Layer 3: callback 线程 abort signal 到主线程"""
        if session_id != self._session_id:
            logger.debug(f"stale abort signal session={session_id}")
            return
        logger.error(f"🚨 [main] 收到 audio abort: reason={reason}")
        if self._current_session:
            self._current_session.transition(SessionState.ABORTED, reason=reason)
        notifier.notify("FastVoice Pro", "麦克风未采到声音，请重试")
        # 立即回 IDLE，不等 ASR / LLM
        try:
            if self.audio_capture:
                self.audio_capture.stop_recording()
                self.audio_capture = None
        except Exception as e:
            logger.error(f"abort 路径 stop 异常: {e}")
        self._force_idle()

    def _on_auto_stop_main(self, session_id: int, audio_data: bytes, translate: bool):
        """录音超时自动停止 → 主线程 finalize（和正常释放走相同路径）"""
        if session_id != self._session_id:
            logger.debug(f"stale auto_stop signal session={session_id}")
            return
        logger.info(f"⏰ 录音超时自动停止: {len(audio_data)} bytes")
        self._voice_overlay.hide_overlay()
        if self._current_session:
            self._current_session.transition(SessionState.FINALIZING)
        self._trace["asr_in"] = time.perf_counter()
        self.asr_worker.process_audio(audio_data)
        self.audio_capture = None
        # 强制把状态机拉到 IDLE(press 路径会在 ASR 回调后再设)
        self._transition_state(AppState.IDLE)

    def _log_trace(self):
        t = self._trace
        if t["press"] is None or t["inject_done"] is None:
            return

        def ms(a, b):
            return f"{(b - a) * 1000:.0f}ms" if (a and b) else "-"

        logger.info(
            "⏱ E2E 录音=%s | ASR=%s | LLM+注入=%s | 总=%s",
            ms(t["press"], t["asr_in"]),
            ms(t["asr_in"], t["asr_done"]),
            ms(t["asr_done"], t["inject_done"]),
            ms(t["press"], t["inject_done"]),
        )

    # ----- LLM 加载 -----

    def _ensure_llm_loaded(self) -> bool:
        if self._llm_engine.is_loaded:
            return True
        if self._llm_load_attempted and not self._llm_available:
            return False

        self._llm_load_attempted = True
        model_path = PROJECT_ROOT / "models" / "llm" / "Qwen_Qwen3-1.7B-GGUF_Qwen3-1.7B-Q8_0.gguf"
        if not model_path.exists():
            logger.error(f"LLM 模型未找到: {model_path}")
            self._llm_available = False
            return False

        ok = self._llm_engine.load(str(model_path))
        self._llm_available = ok
        return ok

    # ----- 文本优化开关 -----

    @property
    def text_optimize_enabled(self) -> bool:
        return self.settings.text_optimize_enabled

    def toggle_text_optimize(self, enabled: bool):
        self.settings.text_optimize_enabled = enabled
        logger.info(f"文本优化已{'启用' if enabled else '禁用'}")
        if hasattr(self, '_act_text_optimize'):
            self._act_text_optimize.setChecked(enabled)

    # ----- 语音浮窗开关 -----

    @property
    def overlay_enabled(self) -> bool:
        return self.settings.get("ui.overlay_enabled", True)

    @overlay_enabled.setter
    def overlay_enabled(self, value: bool):
        self.settings.set("ui.overlay_enabled", value)

    def toggle_overlay(self, enabled: bool):
        self.overlay_enabled = enabled
        logger.info(f"语音浮窗已{'启用' if enabled else '禁用'}")
        if hasattr(self, '_act_overlay'):
            self._act_overlay.setChecked(enabled)

    # ----- 翻译方向 -----

    def set_translate_direction(self, direction: str):
        self.settings.translate_direction = direction
        logger.info(f"翻译方向: {direction}")
        self._sync_translate_menu()

    def _sync_translate_menu(self):
        cur = self.settings.translate_direction
        if hasattr(self, '_translate_actions'):
            for code, act in self._translate_actions.items():
                act.setChecked(code == cur)

    # ----- 设置窗口（精简版）-----

    def show_settings(self):
        try:
            from ui import SettingsWindow
            self.hotkey_manager.clear_pressed_keys()
            if self.settings_window is None:
                self.settings_window = SettingsWindow(apply_callback=self.apply_settings)
            self.settings_window.show()
            self.settings_window.raise_()
            self.settings_window.activateWindow()
        except Exception as e:
            logger.error(f"打开设置失败: {e}", exc_info=True)

    def apply_settings(self, changed_settings: dict = None) -> bool:
        """简化版：只重新加载快捷键"""
        try:
            voice_hotkey = self.settings.voice_input_hotkey
            translate_hotkey = self.settings.quick_translate_hotkey
            voice_mode = self.settings.voice_input_mode
            translate_mode = self.settings.translate_mode
            self.hotkey_manager.reconfigure(voice_hotkey, translate_hotkey, voice_mode, translate_mode)
            return True
        except Exception as e:
            logger.error(f"apply_settings: {e}")
            return False


# ==================== 入口 ====================
def main():
    logger.info("=" * 60)
    logger.info(f"🚀 {APP_NAME} v{VERSION} 启动中...")
    logger.info("=" * 60)

    # Pro v2.0.6: 检查是否由 restart_guard 触发的自重启
    # 如有，记日志并稍后给用户一个"已恢复"的提示
    _restart_marker = restart_guard.consume_restart_marker()

    if is_already_running():
        logger.warning("已有实例运行，退出")
        sys.exit(0)
    write_pid_file()

    qt_app = QApplication(sys.argv)
    qt_app.setQuitOnLastWindowClosed(False)

    app = FastVoiceProApp()
    if not app.start():
        logger.error("启动失败")
        remove_pid_file()
        sys.exit(1)

    # 托盘图标
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon()
        icon_path = PROJECT_ROOT / "assets" / "icon.png"
        if icon_path.exists():
            tray.setIcon(QIcon(str(icon_path)))
        else:
            tray.setIcon(qt_app.style().standardIcon(qt_app.style().StandardPixmap.SP_ComputerIcon))
        tray.setToolTip(f"{APP_NAME} v{VERSION}")

        menu = QMenu()
        act_settings = QAction("设置", menu)
        act_settings.triggered.connect(app.show_settings)
        menu.addAction(act_settings)
        menu.addSeparator()
        # v2.1: 文本优化
        act_text_optimize = QAction("文本优化", menu)
        act_text_optimize.setCheckable(True)
        act_text_optimize.setChecked(app.text_optimize_enabled)
        act_text_optimize.triggered.connect(app.toggle_text_optimize)
        menu.addAction(act_text_optimize)
        app._act_text_optimize = act_text_optimize
        # v2.1: 语音浮窗
        act_overlay = QAction("语音浮窗", menu)
        act_overlay.setCheckable(True)
        act_overlay.setChecked(app.overlay_enabled)
        act_overlay.triggered.connect(app.toggle_overlay)
        menu.addAction(act_overlay)
        app._act_overlay = act_overlay
        # v2.1: 翻译方向子菜单 (6 语言 × 5 目标 = 30 对)
        menu_translate = QMenu("翻译方向", menu)
        app._translate_actions = {}
        for src, src_name in app.settings.TRANSLATE_LANGS.items():
            sub = QMenu(src_name, menu_translate)
            for code, label in app.settings.translate_pairs_by_src[src]:
                target = label.split(" → ")[1]
                act = QAction(target, sub)
                act.setCheckable(True)
                act.triggered.connect(lambda checked, c=code: app.set_translate_direction(c))
                app._translate_actions[code] = act
                sub.addAction(act)
            menu_translate.addMenu(sub)
        app._sync_translate_menu()
        menu.addMenu(menu_translate)
        menu.addSeparator()
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(qt_app.quit)
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.show()

    qt_app.aboutToQuit.connect(app.shutdown)
    qt_app.aboutToQuit.connect(remove_pid_file)

    logger.info("✓ 应用启动完成 - 通过托盘图标打开设置")

    # Pro v2.0.6: 自重启完成后给用户一个"已恢复"反馈
    if _restart_marker is not None:
        logger.info(f"♻️ 自重启完成: marker={_restart_marker}")
        # 延迟 1.5s 通知，避免跟 execv 前那条"正在重启…"叠在一起
        QTimer.singleShot(1500, lambda: notifier.notify(
            "FastVoice Pro", "✅ 麦克风已恢复，可以继续使用"
        ))

    sys.exit(qt_app.exec())


if __name__ == "__main__":
    main()
