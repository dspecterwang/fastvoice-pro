# FastVoice Pro 2.0 架构设计文档

> 版本：v2.0.0-dev
> 创建日期：2026-05-16
> 基线：FastVoice v1.5.8

---

## 1. 设计原则

1. **稳定第一**：直接继承 v1.5.8 已验证的稳定模块和教训，不重新发明轮子
2. **乐观注入**：用户感知延迟 = ASR 延迟，LLM 在后台优化
3. **失败优雅降级**：LLM 任何失败都自动 fallback，绝不影响基础听写
4. **接口化**：LLM 引擎、Mode 系统、推理后端都是可替换接口
5. **数据驱动决策**：LLM 选型必须基于阶段 0 基准测试结果

---

## 2. 模块边界

```
fastvoice-pro/
├── core/         # 继承 v1.5.8 稳定模块
├── llm/          # 🆕 LLM 集成（新增）
├── benchmark/    # 🆕 基准测试
├── ui/           # PyQt6 界面
├── config/       # 配置管理
├── storage/      # 数据存储
├── external/     # 兜底（CT-Transformer）
├── models/       # 模型存储（asr / llm）
├── scripts/      # 部署脚本
└── tests/        # 测试
```

### 2.1 core/ — 从 v1.5.8 继承的稳定模块

| 模块 | 来源 | 改动 |
|------|------|------|
| `hotkey_manager.py` | v1.5.8 | 复制，去掉 v1.x 兼容代码 |
| `pyobjc_keyboard_listener.py` | v1.5.8 | 复制，含 v1.5.1 V 键修复 |
| `audio_capture.py` | v1.5.8 | 复制，含 v1.5.8 P0-1 / P0-3 修复 |
| `asr_engine.py` | v1.5.8 | 复制，接口化 |
| `asr_worker.py` | v1.5.8 | 复制 |
| `text_injector_macos.py` | v1.5.8 | 复制，含 v1.5.1 Event Tap 禁用 |
| `text_injector.py` | v1.5.8 | 复制，平台分发 |
| `memory_manager.py` | v1.5.8 | 复制 |
| `exceptions.py` | v1.5.8 | 复制 + 新增 LLM 异常 |
| `recovery.py` | v1.5.8 | 复制 |

**不继承的模块**：
- `marianmt_engine.py` — 被 LLM 取代
- `text_postprocessor.py` 中的正则部分 — 被 LLM 取代
- `punctuation_restorer.py` — 仅作为 fallback 备用，不再是主路径

### 2.2 llm/ — v2.0 全新模块

```
llm/
├── __init__.py
├── llm_worker.py      # 异步 LLM 线程（套用 v1.5.8 P0-2 翻译异步化模式）
├── llm_engine.py      # llama-cpp-python 封装（接口化，可换 MLX）
├── model_manager.py   # 模型下载/切换/加载/校验
├── prompt_builder.py  # Mode → prompt 映射
├── safety.py          # 输出合理性检查
├── fallback.py        # 失败兜底链
└── modes/             # 6 个 Mode YAML
    ├── default.yaml
    ├── email.yaml
    ├── im.yaml
    ├── code.yaml
    ├── translate_zh2en.yaml
    └── translate_en2zh.yaml
```

#### llm_worker.py 设计要点（继承 v1.5.8 P0-2 模式）

```python
class LLMWorker:
    """异步 LLM 推理 worker，单 worker ThreadPoolExecutor"""
    
    def __init__(self, llm_engine, safety, fallback, qt_signal_done, qt_signal_failed):
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._engine = llm_engine
        self._safety = safety
        self._fallback = fallback
        self._signal_done = qt_signal_done       # Qt signal 回主线程
        self._signal_failed = qt_signal_failed
        self._is_shutting_down = False           # 防线 1
    
    def submit(self, raw_text, mode, session_id):
        """主线程调用，立即返回（异步）"""
        if self._is_shutting_down:
            return  # 防线 1
        future = self._executor.submit(self._run, raw_text, mode, session_id)
    
    def _run(self, raw_text, mode, session_id):
        try:
            with timeout(3.0):  # 硬超时
                result = self._engine.generate(prompt, max_tokens=200)
            
            if self._is_shutting_down:
                return  # 防线 2
            if not self._safety.check(raw_text, result):
                self._signal_failed.emit(session_id, "safety_failed")
                return
            
            self._signal_done.emit(session_id, result)
        except Exception as e:
            self._signal_failed.emit(session_id, str(e))
    
    def shutdown(self):
        self._is_shutting_down = True
        self._executor.shutdown(wait=True, cancel_futures=True)
```

#### safety.py 检查规则

| 规则 | 触发条件 | 行动 |
|------|---------|------|
| `length_check` | `len(output) > len(input) * 2.5` | 拒绝 |
| `digit_preservation` | 输入有数字，输出该数字消失/变化 | 拒绝 |
| `english_term_preservation` | 输入有 `[A-Z][a-zA-Z]+`（>2字符），输出该词消失 | 拒绝 |
| `not_empty` | 输出空字符串 | 拒绝 |
| `no_meta_language` | 输出含"好的"/"已为您"/"以下是" | 截取主体或拒绝 |
| `no_repeated_generation` | 同一 5-gram 出现 ≥ 3 次 | 拒绝 |

#### fallback.py 兜底链

```
LLM
 ↓ 失败/超时/safety 拒绝
CT-Transformer (281MB) + 简单正则
 ↓ 失败
原始 ASR 文字（不做后处理）
```

### 2.3 状态机（继承 v1.5.8 + 新增 LLM 状态）

```
IDLE
  │ (按键按下)
  ▼
VOICE_RECORDING
  │ (按键松开)
  ▼
TAIL_COLLECTING (200ms 尾音)
  │
  ▼
ASR_PROCESSING
  │ (ASR 出结果)
  ▼
INJECTED_RAW              ← 🆕 v2.0：乐观注入完成
  │ (LLM 后台跑)
  ├─ LLM_PROCESSING       ← 🆕 v2.0
  │  │
  │  ├─ LLM_DONE → REPLACE_TEXT → IDLE
  │  ├─ LLM_FAILED → FALLBACK_CT → IDLE
  │  └─ LLM_TIMEOUT → IDLE（保留原文）
  │
  └─ (用户开始打字) → CANCEL_REPLACE → IDLE
```

**关键状态约束**：
- `INJECTED_RAW` 时用户可以正常使用键盘
- `LLM_PROCESSING` 期间检测到键盘活动 → 取消替换（防破坏用户操作）
- 任何状态下 `_is_shutting_down=True` → 立即跳到 IDLE

---

## 3. 关键设计细节

### 3.1 乐观注入实现

```python
# main.py
def _on_asr_done(self, session_id, raw_text):
    # 1. 立即注入原始文字
    self._injector.inject(raw_text)
    self._transition_state(ASR_PROCESSING, INJECTED_RAW)
    
    # 2. 异步提交 LLM 优化
    if self._settings.llm_enabled:
        self._llm_worker.submit(raw_text, self._current_mode, session_id)
        self._transition_state(INJECTED_RAW, LLM_PROCESSING)
        # 记录用户键盘活动起点，用于 cancel 检测
        self._user_activity_baseline = self._listener.get_activity_count()

@pyqtSlot(int, str)
def _on_llm_done(self, session_id, optimized_text):
    # 防线 3（主线程）
    if self._is_shutting_down:
        return
    if session_id != self._current_session_id:
        return  # 已经是下一次输入了
    if self._listener.get_activity_count() > self._user_activity_baseline:
        return  # 用户已经在打字，放弃替换
    
    # select-all + paste 静默替换
    self._injector.replace_last_injection(
        old_length=len(self._last_raw_text),
        new_text=optimized_text
    )
    self._transition_state(LLM_PROCESSING, IDLE)

@pyqtSlot(int, str)
def _on_llm_failed(self, session_id, reason):
    if self._is_shutting_down:
        return
    if session_id != self._current_session_id:
        return
    
    # 尝试 CT-Transformer 兜底
    fallback_text = self._fallback.process(self._last_raw_text)
    if fallback_text and fallback_text != self._last_raw_text:
        self._injector.replace_last_injection(
            old_length=len(self._last_raw_text),
            new_text=fallback_text
        )
    self._transition_state(LLM_PROCESSING, IDLE)
```

### 3.2 Mode 自动切换

```python
# llm/mode_router.py
class ModeRouter:
    def __init__(self, modes_config):
        self._modes = modes_config
        self._workspace = NSWorkspace.sharedWorkspace()
    
    def auto_detect(self) -> str:
        """根据前台 App 自动选择 Mode"""
        front_app = self._workspace.frontmostApplication()
        bundle_id = front_app.bundleIdentifier()
        app_name = front_app.localizedName()
        
        for mode_name, mode_cfg in self._modes.items():
            if bundle_id in mode_cfg.get("bundle_ids", []):
                return mode_name
            if app_name in mode_cfg.get("app_names", []):
                return mode_name
        
        return "default"
```

### 3.3 LLM 引擎接口化

```python
# llm/llm_engine.py
class LLMEngine(ABC):
    @abstractmethod
    def load(self, model_path: str) -> bool: ...
    
    @abstractmethod
    def generate(self, prompt: str, max_tokens: int, temperature: float) -> str: ...
    
    @abstractmethod
    def unload(self): ...

class LlamaCppEngine(LLMEngine):
    """llama-cpp-python 实现（默认）"""
    def load(self, model_path):
        from llama_cpp import Llama
        self._llama = Llama(
            model_path=model_path,
            n_ctx=2048,
            n_gpu_layers=-1,  # Metal 全卸载
            verbose=False
        )
    # ...

class MLXEngine(LLMEngine):
    """MLX 实现（未来可换）"""
    pass
```

---

## 4. 稳定性设计（继承 v1.5.8 全部教训）

### 4.1 三道防线（继承 v1.5.8 P0-2）

| 防线 | 位置 | 检查 |
|------|------|------|
| 1 | LLM Worker submit 入口 | `_is_shutting_down` |
| 2 | LLM 推理完成时 | `_is_shutting_down` + injector 全局关闭标志 |
| 3 | 主线程槽函数注入前 | `_is_shutting_down` + session_id 匹配 + 用户活动检测 |

### 4.2 Shutdown 顺序

```python
def shutdown(self):
    self._is_shutting_down = True
    
    # 1. 停止键盘监听（CGEventTapEnable False）— v1.5.1 修复
    self._listener.stop()
    
    # 2. 停止录音
    self._audio_capture.stop()
    
    # 3. 取消 ASR 任务
    self._asr_worker.shutdown(wait=False)
    
    # 4. 取消 LLM 任务
    self._llm_worker.shutdown()  # cancel_futures=True
    
    # 5. 卸载 LLM 模型（释放内存）
    self._llm_engine.unload()
    
    # 6. injector cleanup（不发按键事件）— v1.5.1 修复
    self._injector.cleanup()
    
    # 7. PyQt 应用退出
    QApplication.quit()
```

### 4.3 资源监控

| 资源 | 监控阈值 | 行动 |
|------|---------|------|
| 内存占用 | > 80% 系统内存 | 卸载 LLM，降级到 v1.5.x 模式 |
| LLM 推理时长 | > 3s | 中断，走 fallback |
| ASR 推理时长 | > 5s | 已有 v1.5.8 watchdog |
| 连续推理次数 | 每 50 次 | 主动 GC（v1.5.8 已有）|

---

## 5. 性能预算

### 5.1 时延预算（M5 16GB）

```
用户按键松开
  ↓ 200ms (TAIL_COLLECTING)
ASR 开始
  ↓ ~250ms (SenseVoice on M5)
原始文字注入光标 ←──────── 用户感知到这里
  ↓
LLM 后台开始 (并行)
  ↓ ~200ms TTFT
  ↓ ~800ms 生成 50 tokens
LLM 完成
  ↓ ~100ms (select-all + paste)
优化版本替换原文
```

**用户感知延迟 = 200 + 250 = 450ms**（与 v1.5.8 相当或更快）
**全流程延迟 = 450 + 1000 + 100 = 1550ms**（用户已经看到结果）

### 5.2 内存预算

| 模块 | 内存 |
|------|------|
| Python + PyQt6 | ~150MB |
| SenseVoice (sherpa-onnx) | ~250MB |
| LLM (Qwen3-1.7B Q4) | ~1.6GB |
| CT-Transformer (兜底，按需加载) | ~300MB |
| **总计（峰值）** | **~2.3GB** |

M5 16GB 完全可承受。

### 5.3 包体预算

| 模块 | 大小 |
|------|------|
| Python 运行时 + 依赖 | ~400MB |
| SenseVoice 模型 | 229MB |
| LLM 模型（Qwen3-1.7B Q4） | 1,200MB |
| CT-Transformer（兜底） | 281MB |
| 代码 + 资源 | ~50MB |
| **总计** | **~2.2GB** |

---

## 6. 测试策略

### 6.1 单元测试（tests/unit/）
- `safety.py` 所有规则
- `prompt_builder.py` Mode 加载
- `model_manager.py` 下载校验

### 6.2 集成测试（tests/integration/）
- ASR + LLM 端到端文本流
- LLM 失败 fallback 链
- Mode 切换

### 6.3 端到端测试（tests/e2e/）
- 完整语音 → 注入流程（含真实模型）
- 退出测试 50 次无乱注入
- 连续 100 次推理无内存泄漏

### 6.4 基准测试（benchmark/）
- 4 个候选 LLM × 20 条测试用例
- 详见 BENCHMARK.md

---

## 7. 已知技术债 / 未来工作

### v2.0 不做（v2.1+）
- 流式识别（说边出）
- Modes 商店（用户分享 prompt）
- 词典/术语库
- iOS 端

### 长期演进路径
- v2.0：本地 ASR + 本地 LLM
- v2.5：评估 Parakeet v3 / Qwen3-ASR 替换 SenseVoice
- v3.0：评估端到端语音模型（如 Gemma 3n / GPT-4o-audio 类本地化版本）

---

## 8. 版本说明

| 版本 | 日期 | 状态 |
|------|------|------|
| v2.0.0-dev | 2026-05-16 | 设计阶段 |
| v2.0.0-alpha | TBD | 阶段 0-2 完成 |
| v2.0.0-beta | TBD | 阶段 3-4 完成 |
| v2.0.0 | TBD | 全部验收通过 |
