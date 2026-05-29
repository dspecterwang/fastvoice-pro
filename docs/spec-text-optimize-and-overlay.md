# FastVoice Pro — 文本优化 & 语音输入浮窗 设计规格 v1.0

> 日期: 2026-05-29
> 状态: 待确认
> 基线: v2.0.1-dev

---

## 1. 背景与目标

### 1.1 需求概述

| # | 需求 | 优先级 |
|---|------|--------|
| 1 | **文本优化（开关）**：语音输入时 LLM 对文本进行结构化格式化 + 理解自修正指令 | P0 |
| 2 | **语音输入浮窗**：录音时在 Mac 刘海/灵动岛区域显示脉冲动画，告知用户正在语音输入 | P1 |

### 1.2 核心原则

- 开关独立：文本优化作为独立开关，不影响现有 LLM 基础优化（去填充词、修标点、改错字）
- 失败降级：LLM 格式化失败 → fallback 到基础优化结果，绝不影响听写功能
- 数据驱动：测试结果决定分阶段实施

---

## 2. 可行性测试结论

> 测试日期: 2026-05-29
> 模型: Qwen3-1.7B-Q8_0 (GGUF, 1.83GB)
> 测试用例: 5 类场景 × 3 种策略 (单阶段 / 两阶段 / few-shot)

### 2.1 策略对比

| 策略 | 延迟 | 结构化修正 | 模糊修正 | 综合 |
|------|------|-----------|---------|------|
| A 单阶段增强 prompt | 292ms | 0% | 0% | 0/5 |
| B 两阶段（编辑→格式化）| 936ms | 20% | 0% | 1/5 |
| **C few-shot** | **292ms** | **100%** | **0%** | **3/5** |

### 2.2 决策

| 能力 | 可行 | 方案 | 阶段 |
|------|------|------|------|
| 序号格式化 | ✅ | 单阶段，增强 system prompt | v2.1 |
| 结构化自修正（明确的删除/替换） | ✅ | few-shot prompt | v2.2 |
| 模糊措辞修正 | ❌ | 需更大模型，暂不做 | - |

**分阶段实施**：

```
v2.1 (本次):  文本优化开关 = 序号格式化 + 去冗余前缀
v2.2 (后续):  文本优化开关 升级 = few-shot 结构化自修正
```

---

## 3. 需求 v2.1：文本优化开关 + 语音输入浮窗

### 3.1 文本优化开关

#### 3.1.1 功能描述

在现有 LLM 基础优化（去填充词/修标点/改错字）之后，增加格式化层：

| 输入特征 | 输出格式 |
|---------|---------|
| "第一xxx 第二xxx 第三xxx" | 1. xxx\n2. xxx\n3. xxx |
| "首先xxx 其次xxx 最后xxx" | 1. xxx\n2. xxx\n3. xxx |
| "需要xxx 还有xxx 还要xxx" | - xxx\n- xxx\n- xxx |
| "不对X"（前缀否定） | 消除"不对"，保留后面修正内容 |

#### 3.1.2 开关设计

- **位置**：系统托盘菜单 → `文本优化` (checkable)
- **默认**：关闭
- **行为**：
  - 关闭 → LLM 走现有基础优化（unchanged）
  - 开启 → LLM 基础优化 + 格式化层
- **独立于 Mode**：翻译模式自动禁用

#### 3.1.3 实现要点

```
修改文件:
  config/settings.py        # + text_optimize_enabled: bool = False
  config/constants.py       # + DEFAULT_TEXT_OPTIMIZE = False
  llm/prompt_builder.py     # build() + text_optimize 参数，拼接格式化指令
  main.py                   # 菜单加 checkable action，传参到 LLMWorker

不复用翻译 worker 线程，和基础优化用同一个 LLM 调用（不增加延迟）。
```

#### 3.1.4 预期效果

| 输入 | 开关关闭 | 开关开启 |
|------|---------|---------|
| "第一要优化性能 第二增加缓存 第三改进接口" | 第一要优化性能，第二增加缓存，第三改进接口 | 1. 优化性能\n2. 增加缓存\n3. 改进接口 |
| "需要改登录 还有权限 还要日志脱敏" | 需要改登录，还有权限，还要日志脱敏 | - 改登录\n- 权限\n- 日志脱敏 |

### 3.2 语音输入浮窗

#### 3.2.1 视觉设计

```
         ┌──────────────────────────┐
  notch  │     (Mac 刘海区域)        │
         └──────────────────────────┘
                    ↓ 间距 6px
         ┌─────────────────────┐
         │   🎤 │ 正在语音输入   │  ← 半透明浮窗 (圆角 12px)
         └─────────────────────┘
              160×36 px
        毛玻璃底色 rgba(30,30,30,0.85)
        图标脉冲 + 文字呼吸
```

| 元素 | 规格 |
|------|------|
| 尺寸 | 160×36 px |
| 圆角 | 12 px |
| 背景 | `rgba(30, 30, 30, 0.85)` 毛玻璃效果 |
| 图标 | 🎤 emoji 或自定义麦克风 SVG (18×18) |
| 文字 | "正在语音输入" (12px, SF Pro, #FFFFFF) |
| 间距 | 图标↔文字 8px |
| 位置 | 屏幕水平居中, Y = 24px (刘海下方 6px) |
| 阴影 | `0 4px 12px rgba(0,0,0,0.4)` |

#### 3.2.2 动画设计

**脉冲动画（图标）**：
```
scale: 1.0 → 1.2 → 1.0 (持续 800ms, ease-in-out, 循环)
```

**呼吸动画（整体窗口）**：
```
opacity: 1.0 → 0.6 → 1.0 (持续 1600ms, ease-in-out, 循环)
```

两个动画相位差 400ms，形成交替呼吸感，不单调。

#### 3.2.3 行为

| 事件 | 动作 |
|------|------|
| 录音开始 | 浮窗 fade in (200ms) → 启动脉冲+呼吸动画 |
| 录音中 | 动画持续循环 |
| 录音结束 | 动画停止 → 浮窗 fade out (300ms) → hide() |
| 异常退出 | 直接 hide()，不做渐隐 |

- **不接收鼠标事件**：`WA_TransparentForMouseEvents`
- **不抢焦点**：`WindowDoesNotAcceptFocus` + `ShowWithoutActivating`
- **多屏幕**：跟随主屏幕
- **无刘海机型**：Y = 4px (紧贴屏幕顶部)
- **全屏应用**：WindowStaysOnTopHint 保证可见

#### 3.2.4 位置计算

```python
def _calculate_position(self):
    screen = QApplication.primaryScreen()
    if not screen:
        return
    geom = screen.availableGeometry()  # 不含 menu bar 的区域
    center_x = geom.center().x()
    
    # Mac 有刘海机型：Y = 26 (刘海下方)
    # 无刘海/外接屏：Y = 4
    y_offset = 26 if self._has_notch() else 4
    
    self.move(center_x - self.width() // 2, y_offset)

def _has_notch(self):
    """检测刘海：menu bar 高度 > 24px 视为有刘海"""
    screen = QApplication.primaryScreen()
    if not screen:
        return False
    full = screen.geometry()
    avail = screen.availableGeometry()
    return (full.height() - avail.height()) > 30
```

#### 3.2.5 实现

```
新增文件:
  ui/overlay_window.py   # VoiceOverlay(QWidget)

类结构:
  class VoiceOverlay(QWidget):
      __init__(self, parent=None)
          # 窗口属性: FramelessWindowHint | Tool | WindowStaysOnTopHint
          # 透明背景: WA_TranslucentBackground | WA_TransparentForMouseEvents
          # 不抢焦点: WA_ShowWithoutActivating | WindowDoesNotAcceptFocus
          # 构建 UI: mic_icon + label
      
      show_animated(self)
          # fade in 200ms → 启动脉冲+呼吸动画
      
      hide_animated(self)
          # fade out 300ms → 停止动画 → super().hide()
      
      start_pulse(self)
          # QPropertyAnimation 循环缩放
      
      start_breathe(self)
          # QGraphicsOpacityEffect + QPropertyAnimation 循环透明度
      
      _calculate_position(self)
          # 检测刘海 → 计算 Y → move()
      
      paintEvent(self, event)
          # QPainter: 圆角矩形 + 半透明背景 + 阴影

集成点 (main.py):
  self._overlay = VoiceOverlay()
  录音开始 → self._overlay.show_animated()
  录音结束 → self._overlay.hide_animated()
  退出保护 → self._overlay.hide()
```

#### 3.2.6 macOS 兼容性

| 特性 | 兼容方案 |
|------|---------|
| 刘海机型 | `_has_notch()` 检测 → 调整 Y 偏移 |
| 外接显示器 | 跟随主屏幕 |
| 暗色模式 | 背景色自适应（系统 API 检测） |
| 全屏应用 | `WindowStaysOnTopHint` 保证在最顶层 |
| 多桌面/Spaces | `Qt.Tool` 不跟随 Spaces 切换，始终在当前桌面 |

#### 3.2.7 图标来源

**方案 1（优先）**：使用 SF Symbol `mic.fill` — 系统自带，无需额外文件，通过 macOS 原生 API 渲染为 QPixmap。

**方案 2（备用）**：自定义 SVG，放入 `assets/mic_icon.svg`。

决策：先用方案 1（零依赖），如果有视觉问题再切方案 2。

---

## 4. 需求 v2.2：结构化自修正（后续）

### 4.1 触发条件

v2.1 上线验证通过后，升级 `text_optimize` 功能。

### 4.2 功能描述

在 v2.1 格式化基础上，用 few-shot prompt 增加自修正指令理解：

| 修正模式 | 示例 |
|---------|------|
| 明确删除 | "第三不要了" → 移除第三项 |
| 明确替换 | "换成数据库优化" → 替换对应项 |
| 前缀否定 | "不对 我的意思是xxx" → 用 xxx 修正 |

### 4.3 实现

```
修改文件:
  llm/prompt_builder.py     # 预置 few-shot 示例 (2-3 个)
  main.py                   # 菜单名称改为 "文本优化 (增强)"

few-shot 示例:
  示例 1: "第一优化 第二加缓存 第三改接口 不对第三不要 换成数据库优化"
         → "1. 优化\n2. 加缓存\n3. 数据库优化"
  示例 2: "需要改登录 还有权限 算了权限不用改 加日志脱敏"
         → "1. 登录验证\n2. 日志脱敏"
```

### 4.4 不做的

- 模糊措辞修正（"这个方案不太好，我的意思是..."）
- 中间插入/重排
- 这两个需要更大模型（Qwen3-7B+）或云端 LLM

---

## 5. 架构变更

```
Before:
  ASR → 乐观注入 → LLM Worker (基础优化) → 三道防线 → 替换文字

After v2.1:
  ASR → 乐观注入 → LLM Worker:
                      ├─ 基础优化 (always on)
                      └─ 格式化层 (if 文本优化开启)
                   → 三道防线 → 替换文字
  ┌─ 同时: 录音开始 → OverlayWindow.show() ── 脉冲动画 ── 录音结束 → hide()

After v2.2:
  LLM Worker 格式化层升级为 few-shot prompt (含自修正指令理解)
```

---

## 6. 决策记录

| # | 决策 | 理由 |
|---|------|------|
| D1 | 分 v2.1 / v2.2 阶段实施 | 测试数据支撑：格式化可用(5/5)，自修正需 few-shot(3/5) |
| D2 | 选 few-shot 策略 (C) 而非两阶段 (B) | C 延迟 292ms，B 延迟 936ms，C 准确率更高 |
| D3 | 格式化在同一 LLM 调用中完成 | 不增加延迟，prompt 拼接即可 |
| D4 | 浮窗位置选刘海区域而非光标跟随 | 避免焦点冲突、跨应用兼容问题，技术风险更低 |
| D5 | 翻译模式自动禁用文本优化 | 格式化和翻译 prompt 冲突 |
| D6 | v2.2 仅支持明确修正指令 | 模糊修正 1.7B 不可靠，实测 0/2 |

---

## 已知 Bug

### BUG-001: 录音文件未保存

- **发现日期**: 2026-05-29
- **严重程度**: 低（用户不依赖录音回放）
- **现象**: `audio/recordings/` 始终为空，所有录音未被写入磁盘
- **根因**: v1.5.x → v2.0 迁移时漏掉了 `save_audio()` 调用。`audio_capture.py:1057` 有 `save_audio()` 方法，`main.py:150` 有 `_save_audio_executor` 线程池，但 `finalize_recording` 中从未调用
- **修复**: 在 `main.py` 的 `finalize_recording` 中，`stop_recording()` 之后、`process_audio()` 之前，加 `cap.save_audio(audio_data)` + `_save_audio_executor.submit()`
- **参考**: 旧版 `~/Documents/claude/fastvoice/main.py:347` 有正确实现

---

**文档版本**: v1.0
**关联文档**:
- ARCHITECTURE.md — 系统架构
- PRD.md — 产品需求
- memory/fastvoice-pro-qwen3-tuning.md — Qwen3 调优经验
