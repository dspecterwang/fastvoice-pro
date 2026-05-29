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

# v2.1: 文本优化 — 去口语 + 修标点 + 识别列举
_TEXT_OPTIMIZE_SYSTEM = """润色语音转写。第一步必须：删除全部口语填充词（嗯、啊、呃、哦、就是、那个、然后、这个、的话）、加标点、改错字。

第二步：如果原文含"第一/第二/第三"或"首先/其次/最后"→转为编号列表。不含→保持段落。

示例：
输入：嗯现在发现不激进了但是回退了很多嗯就比较保守了
输出：现在发现不激进了，但是回退了很多，就比较保守了。

输入：刚才我又做了一次测试嗯输出的内容好像没有做到我想要的效果你可以看一下日志
输出：刚才我又做了一次测试，输出的内容好像没有做到我想要的效果。你可以看一下日志。

输入：比如说第一他没有把序列号列出来第二没有按照正确的格式进行格式化啊第三我也是还希望有一个结构的输出
输出：1. 他没有把序列号列出来
2. 没有按照正确的格式进行格式化
3. 我还希望有一个结构的输出

输入：第一优化性能 第二加缓存 第三改接口 不对第三不要了 换成数据库优化
输出：1. 优化性能
2. 加缓存
3. 数据库优化"""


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

    def build(self, mode_name: str, text: str, text_optimize: bool = False) -> Optional[tuple]:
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

        # v2.1: 文本优化 — 翻译模式自动禁用，其他模式使用 few-shot 格式化 prompt
        if text_optimize and not cfg.is_translate:
            sys_prompt = _TEXT_OPTIMIZE_SYSTEM

        return prompt, cfg.max_tokens, cfg.temperature, cfg.stop, sys_prompt or None

    def get_mode(self, name: str) -> Optional[ModeConfig]:
        return self._modes.get(name)

    def list_modes(self) -> List[str]:
        return list(self._modes.keys())

    def is_translate_mode(self, name: str) -> bool:
        cfg = self._modes.get(name)
        return cfg.is_translate if cfg else False
