"""
用户词典管理 - ASR 识别后的近音/同音替换

SenseVoice ONNX 不支持 hotword 注入（参考 FunASR issue #2534），
所以只能在后处理阶段做近音替换。
"""
import json
import logging
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)


class UserDictionary:
    """加载并应用 config/user_dict.json 中的替换规则"""

    def __init__(self, dict_path: Optional[Path] = None):
        self._dict_path = dict_path
        self._exact: Dict[str, str] = {}
        self._homophone: Dict[str, str] = {}
        self._loaded = False
        self._mtime: float = 0.0

    def load(self) -> bool:
        if self._dict_path is None:
            from config.constants import CONFIG_DIR
            self._dict_path = CONFIG_DIR / "user_dict.json"

        if not self._dict_path.exists():
            logger.info(f"用户词典不存在，跳过: {self._dict_path}")
            return False

        try:
            with self._dict_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            self._exact = data.get("exact_replace", {}) or {}
            self._homophone = data.get("homophone", {}) or {}
            self._mtime = self._dict_path.stat().st_mtime
            self._loaded = True
            logger.info(
                "用户词典加载完成: exact=%d homophone=%d",
                len(self._exact), len(self._homophone),
            )
            return True
        except Exception as e:
            logger.warning(f"用户词典加载失败: {e}")
            return False

    def _maybe_reload(self) -> None:
        if self._dict_path is None or not self._dict_path.exists():
            return
        try:
            mtime = self._dict_path.stat().st_mtime
            if mtime > self._mtime:
                logger.info("检测到用户词典更新，重新加载")
                self.load()
        except OSError:
            pass

    def apply(self, text: str) -> str:
        if not text:
            return text
        if not self._loaded:
            self.load()
        else:
            self._maybe_reload()

        if not self._exact and not self._homophone:
            return text

        result = text
        for wrong, right in self._exact.items():
            if wrong and wrong in result:
                result = result.replace(wrong, right)
        for wrong, right in self._homophone.items():
            if wrong and wrong in result:
                result = result.replace(wrong, right)
        return result


_instance: Optional[UserDictionary] = None


def get_user_dict() -> UserDictionary:
    global _instance
    if _instance is None:
        _instance = UserDictionary()
    return _instance
