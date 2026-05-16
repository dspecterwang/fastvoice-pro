# core/__init__.py
# 核心功能模块 — FastVoice Pro v2.0
#
# 继承自 v1.5.8，去掉 MarianMT/text_postprocessor（被 LLM 取代）

from .hotkey_manager import HotkeyManager, HotkeyAction
from .audio_capture import AudioCapture
from .asr_engine import ASREngine, get_asr_engine
from .text_injector import TextInjector, get_text_injector

__all__ = [
    "HotkeyManager",
    "HotkeyAction",
    "AudioCapture",
    "ASREngine",
    "get_asr_engine",
    "TextInjector",
    "get_text_injector",
]
