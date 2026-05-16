# core/punctuation_restorer.py
# 中文标点恢复模块 - 基于 CT-Transformer

import logging
import os
import re
from typing import Optional

from config import get_bundle_resource_path, is_frozen

logger = logging.getLogger(__name__)

# v1.5.6: SenseVoice (use_itn=True) 已经会输出带标点的文本（句号/逗号/问号/感叹号、
# 中英文都有）。CT-Transformer 是按"无标点输入"设计的，对带标点的输入会在已有标点
# 旁边再加一个，造成 `。。`/`？？`/`，，`。这里在喂给 CT-Transformer 前把所有标点
# 全部剥掉，让模型从零判断。
_PUNCT_STRIP_RE = re.compile(r"[。，、；：？！,.;:?!]+")


class PunctuationRestorer:
    """
    中文标点恢复器 - 基于 CT-Transformer ONNX 模型

    使用 CT-Transformer (来自 FunASR) 进行中文标点恢复
    模型特点：
    - 支持 CPU 推理，延迟 0.6-3.5ms
    - 模型大小 ~292MB
    - 支持中英混合
    """

    def __init__(self, model_path: Optional[str] = None):
        """
        初始化标点恢复器

        Args:
            model_path: ONNX 模型路径，如果为 None 则使用默认路径
        """
        self._punctuator = None
        self._model_path = model_path or self._get_default_model_path()
        self._initialized = False
        # 失败缓存：一旦初始化失败（模型缺失 / 包未装），后续调用直接走 fallback，
        # 不再重复 import 也不再打 ERROR 日志，避免每次录音刷一遍报错。
        self._init_failed = False
        self._init_failure_reason: Optional[str] = None

    def _get_default_model_path(self) -> str:
        """获取默认模型路径"""
        # 优先检查 bundle 中的模型
        if is_frozen():
            bundle_path = get_bundle_resource_path(
                "external/CT-Transformer-punctuation/cttpunctuator/src/onnx/punc.onnx"
            )
            if bundle_path.exists():
                logger.info(f"使用 bundle 中的标点恢复模型: {bundle_path}")
                return str(bundle_path)
            logger.warning(f"Bundle 中的标点模型不存在: {bundle_path}，尝试用户目录")

        # 默认使用项目外部的 CT-Transformer 模型
        # 从 core/punctuation_restorer.py 上溯两级到 fastvoice 目录
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        model_path = os.path.join(
            project_root,
            "external",
            "CT-Transformer-punctuation",
            "cttpunctuator",
            "src",
            "onnx",
            "punc.onnx"
        )
        return model_path

    def initialize(self) -> bool:
        """
        初始化模型（延迟加载，避免启动时加载）

        Returns:
            bool: 是否初始化成功
        """
        if self._initialized:
            return True
        if self._init_failed:
            return False

        try:
            if not os.path.exists(self._model_path):
                self._mark_failed(
                    f"标点恢复模型不存在: {self._model_path}",
                    hint="将使用规则标点恢复作为 fallback",
                )
                return False

            try:
                from cttPunctuator import CttPunctuator
            except ImportError as e:
                self._mark_failed(
                    f"CT-Transformer 未安装: {e}",
                    hint="如需启用 AI 标点，请安装 external/CT-Transformer-punctuation",
                )
                return False

            logger.info("初始化标点恢复模型...")
            self._punctuator = CttPunctuator()
            self._initialized = True
            logger.info("标点恢复模型初始化完成")
            return True

        except Exception as e:
            self._mark_failed(f"标点恢复模型初始化失败: {e}")
            return False

    def _mark_failed(self, reason: str, hint: Optional[str] = None) -> None:
        """记录初始化失败原因，仅在第一次失败时打 WARNING 一次。"""
        self._init_failed = True
        self._init_failure_reason = reason
        logger.warning(reason)
        if hint:
            logger.warning(hint)

    def restore(self, text: str) -> str:
        """
        恢复文本标点

        Args:
            text: 无标点的文本

        Returns:
            str: 带标点的文本

        Raises:
            RuntimeError: 如果模型尚未尝试过初始化（首次调用且失败）
        """
        if not self._initialized:
            if not self.initialize():
                raise RuntimeError(
                    self._init_failure_reason
                    or "标点恢复模型未初始化，且无法自动加载。请检查模型路径或配置。"
                )

        if not text or not text.strip():
            return text

        # v1.5.6: 剥掉 ASR 已经输出的标点，避免 CT-Transformer 在已有标点旁再加一个
        # 造成 `。。`/`？？`/`，，`
        stripped = _PUNCT_STRIP_RE.sub("", text)
        if not stripped.strip():
            return text

        try:
            result = self._punctuator.punctuate(stripped)[0]
            logger.debug("标点恢复: '%s' → (剥标点)'%s' → '%s'", text, stripped, result)
            return result

        except Exception as e:
            logger.error(f"标点恢复失败: {e}")
            return text

    def is_available(self) -> bool:
        """
        检查标点恢复功能是否可用

        Returns:
            bool: 是否可用
        """
        if self._initialized:
            return True
        if self._init_failed:
            return False
        try:
            return self.initialize()
        except Exception:
            return False


# 单例模式
_instance: Optional[PunctuationRestorer] = None


def get_punctuation_restorer() -> PunctuationRestorer:
    """
    获取标点恢复器单例

    Returns:
        PunctuationRestorer: 标点恢复器实例
    """
    global _instance
    if _instance is None:
        _instance = PunctuationRestorer()
    return _instance
