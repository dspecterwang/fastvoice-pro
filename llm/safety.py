# -*- coding: utf-8 -*-
"""
LLM 输出合理性检查（防止乱改）

详见 docs/safety-rules.md

7 条规则：
  1. not_empty       — 输出非空
  2. length_check    — 长度不超输入 2.5x
  3. no_meta_language — 无元话语
  4. no_repeated_generation — 无重复生成
  5. digit_preservation — 数字保持
  6. english_term_preservation — 英文术语保持（翻译 Mode 跳过）
  7. language_consistency — 语言一致性（翻译 Mode 跳过）
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


META_PATTERNS = [
    r'^好的[，！。,\s]',
    r'^已(经)?为您',
    r'^以下是',
    r'^这是(您|为您)',
    r'^根据您的',
    r'^当然[，！。,\s]',
    r'^没问题[，！。,\s]',
    r'^(处理|修正|整理|清理)后的',
    r'^输出[：:]',
    r'^结果[：:]',
]


@dataclass
class CheckResult:
    passed: bool
    reason: str = ""
    cleaned_text: Optional[str] = None  # 元话语降级后的主体文本


class SafetyChecker:
    """LLM 输出合理性检查器"""

    def __init__(
        self,
        max_length_ratio: float = 2.5,
        max_length_ratio_translate: float = 4.5,
        repeat_n: int = 5,
        repeat_threshold: int = 3,
        chinese_input_threshold: float = 0.7,
        chinese_output_min: float = 0.4,
    ):
        self.max_length_ratio = max_length_ratio
        self.max_length_ratio_translate = max_length_ratio_translate
        self.repeat_n = repeat_n
        self.repeat_threshold = repeat_threshold
        self.chinese_input_threshold = chinese_input_threshold
        self.chinese_output_min = chinese_output_min

    def check(
        self,
        input_text: str,
        output_text: str,
        is_translate_mode: bool = False,
    ) -> CheckResult:
        """完整检查链。失败返回 reason；元话语会被截取主体后重新检查。"""

        if not output_text or not output_text.strip():
            return CheckResult(False, "empty")

        text = output_text.strip()

        # 1. length（翻译 Mode 放宽，中→英常扩展 3-4 倍）
        ratio = self.max_length_ratio_translate if is_translate_mode else self.max_length_ratio
        if len(text) > len(input_text) * ratio:
            return CheckResult(False, "length_exceeded")

        # 2. meta language（可降级处理）
        if self._has_meta_language(text):
            stripped = self._strip_meta(text)
            if stripped and stripped != text:
                text = stripped
            else:
                return CheckResult(False, "meta_only")

        # 3. repeated generation
        if self._has_repeated_ngram(text):
            return CheckResult(False, "repeated_ngram")

        # 4. digit preservation
        if not self._preserves_digits(input_text, text):
            return CheckResult(False, "digit_drift")

        # 5. english term preservation（翻译 Mode 跳过）
        if not is_translate_mode:
            if not self._preserves_english_terms(input_text, text):
                return CheckResult(False, "english_term_drift")

        # 6. language consistency（翻译 Mode 跳过）
        if not is_translate_mode:
            if not self._language_consistent(input_text, text):
                return CheckResult(False, "language_drift")

        return CheckResult(True, "ok", cleaned_text=text)

    # ----- 单条规则 -----

    def _has_meta_language(self, text: str) -> bool:
        for pat in META_PATTERNS:
            if re.match(pat, text):
                return True
        return False

    def _strip_meta(self, text: str) -> str:
        # 例：'好的，处理后的文本是：今天天气真好。' → '今天天气真好。'
        m = re.match(r'^[^：:]*[：:]\s*(.+)$', text, re.DOTALL)
        if m:
            return m.group(1).strip()
        # 移除开头的元话语短句
        for pat in META_PATTERNS:
            text = re.sub(pat + r'.*?[，。,]', '', text, count=1)
        return text.strip()

    def _has_repeated_ngram(self, text: str) -> bool:
        n = self.repeat_n
        threshold = self.repeat_threshold
        if len(text) < n * threshold:
            return False
        counts = {}
        for i in range(len(text) - n + 1):
            gram = text[i:i + n]
            counts[gram] = counts.get(gram, 0) + 1
            if counts[gram] >= threshold:
                return True
        return False

    def _preserves_digits(self, input_text: str, output_text: str) -> bool:
        digits = re.findall(r'\d+(?:\.\d+)?', input_text)
        for d in digits:
            if d not in output_text:
                return False
        return True

    def _preserves_english_terms(self, input_text: str, output_text: str) -> bool:
        # 长度 ≥ 3 的纯英文词（含数字混合的标识符也算）
        terms = re.findall(r'\b[A-Za-z][A-Za-z0-9_]{2,}\b', input_text)
        if not terms:
            return True
        out_lower = output_text.lower()
        for term in terms:
            if term.lower() not in out_lower:
                return False
        return True

    def _language_consistent(self, input_text: str, output_text: str) -> bool:
        in_chinese = self._chinese_ratio(input_text)
        out_chinese = self._chinese_ratio(output_text)
        if in_chinese > self.chinese_input_threshold and out_chinese < self.chinese_output_min:
            return False
        return True

    @staticmethod
    def _chinese_ratio(text: str) -> float:
        if not text:
            return 0.0
        chinese = sum(1 for ch in text if '一' <= ch <= '鿿')
        # 排除标点和空格做分母
        meaningful = sum(1 for ch in text if ch.isalnum() or '一' <= ch <= '鿿')
        return chinese / max(meaningful, 1)
