# Changelog

## [Pro v2.0.3] - 2026-05-20

### 修复
- **尾音丢失（中文最后 1-2 字缺失）**：`core/audio_capture.py::stop_recording`
  - 根因：松开按键瞬间立刻禁用 callback + 拷贝 buffer，PortAudio 硬件 buffer 内
    in-flight 的最后 ~200ms 音频还没经 callback 送达就被丢弃
  - 证据：日志显示 5 次连续录音"音频时长比按键时长短 140-240ms"
  - 修复：禁 callback 前加 tail-grace 自适应等待 — callback 静默 ≥60ms 即跳出，
    上限 300ms 兜底；多数场景实际等待 60-80ms，用户感知接近 0
  - 自测：3 场景（callback 已停 / 持续活跃 / 刚停）全部通过

## [Unreleased] - v2.0.0-dev

### 项目启动
- 创建 fastvoice-pro 独立项目
- 完整设计文档落地：README / PRD / ARCHITECTURE / BENCHMARK
- 启动 4 个候选 LLM 模型并行下载（Qwen2.5-0.5B/1.5B/3B + Qwen3-1.7B GGUF）

### 核心架构（设计阶段）
- ASR + 1 个本地 LLM 一体化架构（替代 v1.5.x 多模型拼装）
- 乐观注入策略：ASR 出结果立即注入，LLM 后台优化后静默替换
- 三道防线沿用 v1.5.8 P0-2 翻译异步化模式
- LLM 失败自动 fallback 到 CT-Transformer + 正则路径

### 模块继承自 v1.5.8
- core/hotkey_manager（含 v1.2.1 状态机重构 + v1.4.0 PyObjC 迁移）
- core/audio_capture（含 v1.5.8 P0-1/P0-3 修复）
- core/text_injector_macos（含 v1.5.1 V 键 + Event Tap 修复）
- core/asr_engine + asr_worker
- core/memory_manager + recovery + exceptions
- external/CT-Transformer-punctuation（作为 fallback）

### 不继承（被 LLM 取代）
- core/marianmt_engine
- core/translate_engine
- core/text_postprocessor 中的正则后处理部分

### 新增模块
- llm/llm_worker（异步 LLM 推理，单 worker ThreadPool + 三道防线）
- llm/llm_engine（llama-cpp-python 封装，接口化）
- llm/model_manager（GGUF 下载 + 切换 + 校验）
- llm/prompt_builder + modes/（6 个 Mode YAML）
- llm/safety（输出合理性检查：长度/数字/英文术语/重复生成）
- llm/fallback（LLM → CT-Transformer → 原文 兜底链）
- benchmark/（4 模型 × 20 用例基准测试套件）

---

## v1.5.8 之前的版本

详见 [../fastvoice/CHANGELOG.md](../fastvoice/CHANGELOG.md)。
