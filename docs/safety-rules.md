# 输出合理性检查规则

> 文件：`llm/safety.py`
> 目的：防止 LLM 把用户没让改的内容改了

---

## 1. 检查时机

LLM 返回 → safety 检查 → 通过则替换 / 不通过则 fallback

```python
# llm/llm_worker.py
def _run(self, raw_text, mode, session_id):
    result = self._engine.generate(prompt)
    
    if not self._safety.check(raw_text, result):
        self._signal_failed.emit(session_id, "safety_failed")
        return
    
    self._signal_done.emit(session_id, result)
```

---

## 2. 规则清单

### Rule 1: length_check（长度异常）

**触发**：`len(output) > len(input) * 2.5`

**理由**：LLM 容易"自由发挥"加内容，2.5 倍是经验值（含标点 + 翻译扩展空间）。

```python
def length_check(input_text, output_text):
    return len(output_text) <= len(input_text) * 2.5
```

### Rule 2: digit_preservation（数字保护）

**触发**：输入中所有数字必须在输出中以**相同形式**出现。

```python
import re

def digit_preservation(input_text, output_text):
    input_digits = re.findall(r'\d+(?:\.\d+)?', input_text)
    for d in input_digits:
        if d not in output_text:
            return False
    return True
```

**例**：
- ❌ 输入 `ROI 是 15%` → 输出 `投资回报率是百分之十五` （15 消失）
- ✅ 输入 `ROI 是 15%` → 输出 `ROI 是 15%。`

### Rule 3: english_term_preservation（英文术语保护）

**触发**：输入中长度 ≥ 3 的英文词必须在输出中出现。

```python
def english_term_preservation(input_text, output_text):
    terms = re.findall(r'\b[A-Za-z]{3,}\b', input_text)
    output_lower = output_text.lower()
    for term in terms:
        if term.lower() not in output_lower:
            return False
    return True
```

**例**：
- ❌ 输入 `我用 React 写了一个 App` → 输出 `我用反应写了一个应用` （React/App 消失）
- ✅ 输入 `我用 React 写了一个 App` → 输出 `我用 React 写了一个 App。`

**例外**：translate Mode 下此规则放宽（允许翻译）。

### Rule 4: not_empty（非空）

**触发**：`output.strip() == ""`

### Rule 5: no_meta_language（无元话语）

**触发**：输出含以下短语之一（位于开头）：
- `好的`、`好的，`、`好的!`
- `已为您`、`已经为您`
- `以下是`、`这是`
- `根据您的`
- `当然`、`没问题`
- `处理后的`、`修正后的`、`整理后的`

```python
META_PATTERNS = [
    r'^好的[，！。]',
    r'^已(经)?为您',
    r'^以下是',
    r'^这是',
    r'^根据您的',
    r'^当然[，！。]',
    r'^没问题[，！。]',
    r'^(处理|修正|整理|清理)后的',
]

def no_meta_language(output_text):
    for pat in META_PATTERNS:
        if re.match(pat, output_text):
            return False
    return True
```

**降级处理**：可以选择"截取主体"而非完全拒绝：
```python
# 例：输出 "好的，处理后的文本是：今天天气真好。"
# 截取后：今天天气真好。
def strip_meta(output_text):
    # 匹配 "...：" 或 "...是：" 后的主体
    m = re.match(r'^[^：:]*[：:]\s*(.+)$', output_text, re.DOTALL)
    if m:
        return m.group(1).strip()
    return output_text
```

### Rule 6: no_repeated_generation（无重复生成）

**触发**：同一 5-gram（5 个连续字符）出现 ≥ 3 次。

```python
def no_repeated_generation(output_text, n=5, threshold=3):
    if len(output_text) < n * threshold:
        return True
    counts = {}
    for i in range(len(output_text) - n + 1):
        gram = output_text[i:i+n]
        counts[gram] = counts.get(gram, 0) + 1
        if counts[gram] >= threshold:
            return False
    return True
```

**例**：
- ❌ `这个方案不错这个方案不错这个方案不错。` （`这个方案不错` 重复 3 次）

### Rule 7: language_consistency（语言一致性）

**触发**：仅在非翻译 Mode。如果输入纯中文，输出包含 ≥ 30% 英文，则拒绝（防止 LLM 自作主张翻译）。

```python
def language_consistency(input_text, output_text, is_translate_mode=False):
    if is_translate_mode:
        return True
    
    input_chinese_ratio = chinese_char_ratio(input_text)
    output_chinese_ratio = chinese_char_ratio(output_text)
    
    if input_chinese_ratio > 0.7 and output_chinese_ratio < 0.4:
        return False
    return True
```

---

## 3. 检查执行顺序

```python
class SafetyChecker:
    def check(self, input_text, output_text, mode='default'):
        is_translate = mode.startswith('translate_')
        
        # 1. 廉价检查先做
        if not self.not_empty(output_text):
            return False, 'empty'
        if not self.length_check(input_text, output_text):
            return False, 'length'
        
        # 2. 元话语检查（可降级处理）
        if not self.no_meta_language(output_text):
            output_text = self.strip_meta(output_text)
            if not self.not_empty(output_text):
                return False, 'meta_only'
        
        # 3. 重复生成
        if not self.no_repeated_generation(output_text):
            return False, 'repeated'
        
        # 4. 数字保护（翻译 Mode 也保护数字）
        if not self.digit_preservation(input_text, output_text):
            return False, 'digit_drift'
        
        # 5. 英文术语保护（翻译 Mode 跳过）
        if not is_translate:
            if not self.english_term_preservation(input_text, output_text):
                return False, 'term_drift'
        
        # 6. 语言一致性
        if not self.language_consistency(input_text, output_text, is_translate):
            return False, 'lang_drift'
        
        return True, output_text
```

---

## 4. 测试覆盖

`tests/unit/test_safety.py` 必须覆盖：
- 每条规则各 5 个 positive + 5 个 negative case
- 边界情况（空字符串、超长字符串、纯符号）
- 翻译 Mode 的特殊处理
- 元话语降级处理

---

## 5. 调优记录

> 实测后填入

| 日期 | 调整 | 理由 |
|------|------|------|
| TBD | TBD | TBD |
