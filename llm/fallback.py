# -*- coding: utf-8 -*-
"""
LLM 失败兜底链

LLM 失败/超时/safety 拒绝
  ↓
CT-Transformer + 简单正则
  ↓
原始 ASR 文字（绝不让用户看到空白）
"""
from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)


class FallbackProcessor:
    """
    LLM 失败的兜底处理器

    复用 v1.5.8 的 CT-Transformer 标点恢复 + 简单正则去填充词
    """

    FILLER_PATTERNS = [
        r'(嗯+)',
        r'(啊+)',
        r'(呃+)',
        r'(那个那个)',
        r'(这个这个)',
        r'(就是就是)',
    ]

    def __init__(self, punctuation_restorer=None):
        """
        Args:
            punctuation_restorer: 可选的 CT-Transformer 实例（None 则跳过标点）
        """
        self._punc = punctuation_restorer
        self._compiled = [re.compile(p) for p in self.FILLER_PATTERNS]

    def process(self, raw_text: str) -> str:
        """
        兜底处理：去填充词 + 标点恢复

        失败返回原始文本（绝不返回空）
        """
        if not raw_text:
            return raw_text

        text = raw_text

        # 1. 去常见填充词
        try:
            for pat in self._compiled:
                text = pat.sub('', text)
            text = re.sub(r'\s+', ' ', text).strip()
        except Exception as e:
            logger.warning("filler removal failed: %s", e)
            text = raw_text

        # 2. CT-Transformer 标点（如果可用）
        if self._punc is not None:
            try:
                punctuated = self._punc.restore(text)
                if punctuated and len(punctuated) >= len(text) * 0.8:
                    # 标点恢复合理（不会无故缩短）
                    text = punctuated
            except Exception as e:
                logger.warning("punctuation restore failed: %s", e)

        return text or raw_text
