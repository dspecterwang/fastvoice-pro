# Prompt 工程记录

> Mode 配置位于 `llm/modes/*.yaml`
> 此文档记录 prompt 设计原则与调优历史

---

## 1. 设计原则

### 1.1 让 LLM "做减法" 而非 "做加法"

**经验**：1-2B 小模型不擅长生成创意内容，但擅长按规则清理。所以 prompt 要让模型"删"而不是"写"。

❌ 不好：`请把这段口语优化为流畅的书面语`
✅ 更好：`只删除嗯/啊/那个等填充词，其他一字不改`

### 1.2 用约束 + 否定指令（针对 1.7B 弱指令跟随）

❌ 不好：`帮我加标点`
✅ 更好：
```
任务：在以下文本末尾加一个合适的标点（。？！）。
约束：
- 不要修改原文任何字
- 不要解释，直接输出结果
- 不要加引号或前缀

输入：{text}
输出：
```

### 1.3 "直接输出" vs "对话式"

❌ 不好：`你好，请帮我处理...`
✅ 更好：`输入：xxx\n输出：`（让模型补全格式而非对话）

### 1.4 短 prompt 优先（节省 TTFT）

每个 token 都增加 ~5-10ms TTFT。Prompt 控制在 100 tokens 以内。

---

## 2. Mode prompt 模板（v0.1 草稿）

### 2.1 default（清理 + 标点）

```yaml
name: default
description: 清理填充词 + 修正标点（永远启用）
trigger:
  always: true
prompt_template: |
  对以下语音识别文本做最小化清理：
  1. 删除：嗯、啊、呃、那个那个、这个这个、就是就是
  2. 删除连续重复（如"调整调整调整"→"调整"）
  3. 句末加合适标点（。？！）
  4. 其他一字不改

  只输出结果，不解释，不加前缀：

  输入：{text}
  输出：
max_tokens: 200
temperature: 0.1
stop: ["\n\n", "输入：", "Note:", "解释："]
```

### 2.2 email（邮件风格）

```yaml
name: email
description: 改写为邮件正式语气
trigger:
  hotkey: "shift+option"
  bundle_ids: [com.apple.mail, com.microsoft.Outlook, com.readdle.smartemail-Mac]
prompt_template: |
  把以下语音输入改写为邮件正式语气：
  - 保留原意，不增加新内容
  - 使用书面语
  - 不要加问候/落款
  - 不要解释，直接输出

  输入：{text}
  改写：
max_tokens: 250
temperature: 0.3
```

### 2.3 im（即时通讯口语）

```yaml
name: im
description: 即时通讯口语化
trigger:
  hotkey: "ctrl+option"
  bundle_ids: [com.tencent.xinWeChat, com.bytedance.feishu, com.alibaba.DingTalkMac]
prompt_template: |
  把以下语音输入清理为聊天文本：
  - 删除填充词
  - 保持口语化（不要太正式）
  - 短句优先
  - 不解释

  输入：{text}
  输出：
max_tokens: 150
temperature: 0.2
```

### 2.4 code（保留专业术语）

```yaml
name: code
description: 保留 camelCase / 专业术语
trigger:
  hotkey: "alt+option"
  bundle_ids: [com.microsoft.VSCode, com.apple.dt.Xcode, com.jetbrains.intellij]
prompt_template: |
  对以下语音识别文本做清理（针对编程场景）：
  1. 保留所有英文单词原样（如 React、useState、API）
  2. 保留驼峰命名（如 getUserData）
  3. 删除填充词和重复
  4. 加合适标点
  5. 不解释

  输入：{text}
  输出：
max_tokens: 200
temperature: 0.1
```

### 2.5 translate_zh2en

```yaml
name: translate_zh2en
description: 中→英翻译
trigger:
  hotkey: "right_cmd"
prompt_template: |
  Translate the following Chinese to natural English.
  Rules:
  - Keep numbers and English terms unchanged
  - Output only the translation, no explanation

  Chinese: {text}
  English:
max_tokens: 250
temperature: 0.3
```

### 2.6 translate_en2zh

```yaml
name: translate_en2zh
description: 英→中翻译
trigger:
  hotkey: "shift+right_cmd"
prompt_template: |
  把以下英文翻译为自然的中文。
  规则：
  - 保留数字和专有名词不译
  - 只输出译文，不解释

  英文：{text}
  中文：
max_tokens: 250
temperature: 0.3
```

---

## 3. 调优历史

### v0.1（设计阶段）
- 6 个内置 Mode 初版
- 待基准测试后根据实测数据调整

### 待办
- [ ] 跑基准测试，记录每个 Mode 的成功率
- [ ] 针对失败案例调整 prompt
- [ ] 评估是否需要 few-shot examples（会增加 TTFT）
- [ ] 评估 system prompt vs user prompt 哪种更稳

---

## 4. 反例：不要这么写

```yaml
# ❌ 反例：太开放
prompt_template: |
  请帮我处理一下这段语音输入：{text}
```
问题：模型可能加各种"创意"。

```yaml
# ❌ 反例：用了对话格式
prompt_template: |
  User: 帮我清理 "{text}"
  Assistant:
```
问题：可能输出"好的，我已经为您...

```yaml
# ❌ 反例：没有 stop 约束
prompt_template: |
  清理：{text}
  结果：
# 缺 stop: ["\n\n", "解释："]
```
问题：模型可能继续生成"附加说明"。

---

## 5. Stop tokens 通用建议

```yaml
stop:
  - "\n\n"      # 双换行
  - "输入："     # 防止模型续写下一个示例
  - "解释："
  - "Note:"
  - "PS:"
  - "###"
```
