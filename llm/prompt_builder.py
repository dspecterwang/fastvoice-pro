# -*- coding: utf-8 -*-
"""
Mode → Prompt 模板渲染

加载 llm/modes/*.yaml，根据 Mode 名构建最终 prompt。

YAML 格式见 llm/modes/default.yaml。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class ModeConfig:
    name: str
    description: str = ""
    system_prompt: str = ""           # Qwen3 chat 接口的 system 消息
    prompt_template: str = ""          # 用户消息模板（{text} 占位）
    max_tokens: int = 200
    temperature: float = 0.1
    stop: List[str] = field(default_factory=list)
    bundle_ids: List[str] = field(default_factory=list)
    app_names: List[str] = field(default_factory=list)
    hotkey: Optional[str] = None
    is_translate: bool = False


class PromptBuilder:
    """加载 + 渲染 Mode prompt"""

    DEFAULT_STOP = ["\n\n", "输入：", "Input:", "Note:", "解释：", "###"]

    def __init__(self, modes_dir: Path):
        self._modes_dir = Path(modes_dir)
        self._modes: Dict[str, ModeConfig] = {}
        self._load_all()

    def _load_all(self):
        if not self._modes_dir.exists():
            logger.warning("modes_dir not found: %s", self._modes_dir)
            return

        try:
            import yaml  # type: ignore
        except ImportError:
            logger.error("PyYAML not installed; modes cannot be loaded")
            return

        for path in sorted(self._modes_dir.glob("*.yaml")):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                cfg = ModeConfig(
                    name=data.get("name", path.stem),
                    description=data.get("description", ""),
                    system_prompt=data.get("system_prompt", ""),
                    prompt_template=data.get("prompt_template", ""),
                    max_tokens=int(data.get("max_tokens", 200)),
                    temperature=float(data.get("temperature", 0.1)),
                    stop=list(data.get("stop", self.DEFAULT_STOP)),
                    bundle_ids=list((data.get("trigger") or {}).get("bundle_ids", [])),
                    app_names=list((data.get("trigger") or {}).get("app_names", [])),
                    hotkey=(data.get("trigger") or {}).get("hotkey"),
                    is_translate=str(path.stem).startswith("translate_"),
                )
                self._modes[cfg.name] = cfg
                logger.debug("Loaded mode: %s", cfg.name)
            except Exception as e:
                logger.error("Failed to load mode %s: %s", path, e)

        logger.info("Loaded %d modes from %s", len(self._modes), self._modes_dir)

    def build(self, mode_name: str, text: str) -> Optional[tuple]:
        """返回 (prompt, max_tokens, temperature, stop, system_prompt) 或 None"""
        cfg = self._modes.get(mode_name)
        if cfg is None:
            logger.warning("Mode not found: %s, fallback to default", mode_name)
            cfg = self._modes.get("default")
            if cfg is None:
                return None

        try:
            prompt = cfg.prompt_template.format(text=text)
        except Exception as e:
            logger.error("prompt_template render failed for %s: %s", mode_name, e)
            return None

        # system_prompt 自动加 /no_think（关闭 Qwen3 thinking）
        sys_prompt = cfg.system_prompt
        if sys_prompt and "/no_think" not in sys_prompt:
            sys_prompt = "/no_think " + sys_prompt

        return prompt, cfg.max_tokens, cfg.temperature, cfg.stop, sys_prompt or None

    def get_mode(self, name: str) -> Optional[ModeConfig]:
        return self._modes.get(name)

    def list_modes(self) -> List[str]:
        return list(self._modes.keys())

    def is_translate_mode(self, name: str) -> bool:
        cfg = self._modes.get(name)
        return cfg.is_translate if cfg else False
