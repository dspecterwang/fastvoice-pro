# 快人快语 Pro (FastVoice Pro)

> 本地优先的 AI 语音输入助手 — ASR + 本地 LLM，从"听写工具"升级为"懂你的输入助手"

[![Version](https://img.shields.io/badge/version-2.0.0--dev-orange.svg)](.)
[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/)
[![Status](https://img.shields.io/badge/Status-In%20Development-yellow.svg)](.)

---

## 一、与 FastVoice 1.5.x 的关系

| 维度 | FastVoice 1.5.x | **FastVoice Pro 2.0** |
|------|-----------------|----------------------|
| 架构 | ASR + 多个单任务模型拼装 | **ASR + 一个本地 LLM** |
| 语义理解 | ❌ 无 | ✅ LLM 接管 |
| 模型数 | 4 个（ASR/标点/翻译×2）| 2 个（ASR + LLM） |
| 包体 | 1.1GB | 1.4-2.1GB（取决于 LLM 选型） |
| 维护状态 | 仅 bug 修复，不再加新功能 | 全新功能在 2.0 |

**两者并存**：可同时安装使用，不共享配置和模型目录。

---

## 二、核心特性（开发中）

| 功能 | 说明 |
|------|------|
| 🎤 **语音输入** | 沿用 v1.5.8 稳定状态机，按住快捷键说话 |
| 🧠 **LLM 后处理** | 本地 Qwen3 系列 GGUF 模型，去填充词 + 修标点 + 修错字 |
| ⚡ **乐观注入** | ASR 出结果立即注入光标，LLM 后台优化后静默替换 |
| 🎯 **Modes 系统** | 邮件/IM/代码/翻译 6 种风格，可自定义 prompt |
| 🛡️ **三道防线** | 退出无乱注入、超时回退、输出合理性检查 |
| 🔒 **隐私安全** | 全本地运行，零网络依赖 |
| 🍎 **原生体验** | macOS PyObjC 原生键盘 + Quartz CGEvent 注入 |

---

## 三、架构概览

```
┌──────────┐   ┌─────────┐   ┌──────────────┐
│ 快捷键   │──▶│ 录音    │──▶│ ASR Worker   │
│ (PyObjC) │   │ + VAD   │   │ (SenseVoice) │
└──────────┘   └─────────┘   └──────┬───────┘
                                    │ 原始文字
                                    ▼
                          ┌─────────────────┐
                          │ 乐观注入到光标  │ ◀──┐
                          └────────┬────────┘    │
                                   │             │
                                   ▼             │
                  ┌────────────────────────┐    │
                  │ LLM Worker (异步)      │    │
                  │ Mode 路由 → llama-cpp  │    │
                  └────────────┬───────────┘    │
                               │ 优化文字       │
                               ▼                │
                  ┌────────────────────────┐    │
                  │ 三道防线 + safety 检查 │    │
                  └────────┬───────────────┘    │
                           │                     │
              ┌────────────┼────────────┐       │
              │ pass       │ fail       │ to    │
              ▼            ▼            ▼       │
        替换文字      保留原文     CT-Trans    │
                                  fallback ────┘
```

详见 [ARCHITECTURE.md](ARCHITECTURE.md)。

---

## 四、快速开始（开发版）

> 项目仍在开发中，下列指令仅供开发者参考。

```bash
cd ~/Documents/claude/fastvoice-pro

# 安装依赖（Python 3.10+）
pip install -r requirements.txt

# 阶段 0：跑基准测试，决定 LLM 选型（详见 BENCHMARK.md）
bash scripts/run_benchmark.sh

# 启动开发模式
python main.py
```

---

## 五、文档索引

| 文档 | 内容 |
|------|------|
| [PRD.md](PRD.md) | 产品需求文档 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 架构设计文档（详细技术方案） |
| [BENCHMARK.md](BENCHMARK.md) | LLM 选型基准测试（待运行后填充数据） |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更记录 |
| [docs/prompt-engineering.md](docs/prompt-engineering.md) | Prompt 调优记录 |
| [docs/safety-rules.md](docs/safety-rules.md) | 输出合理性规则 |
| [docs/stability-checklist.md](docs/stability-checklist.md) | 稳定性清单（继承 v1.5.8 教训） |

---

## 六、开发约束

- 本项目仅本地开发与本地 commit
- **禁止** push 到 Gitea（继承 fastvoice 项目规则）
- 大量代码继承自 FastVoice v1.5.8，遵循其稳定性约定

---

## 七、致谢

- [FastVoice v1.5.8](../fastvoice/) — 本项目的稳定性基础
- [Sherpa-ONNX](https://github.com/k2-fsa/sherpa-onnx) — ASR 推理框架
- [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) — 多语言 ASR 模型
- [llama.cpp](https://github.com/ggerganov/llama.cpp) — LLM 推理引擎
- [Qwen](https://github.com/QwenLM) — 本地 LLM 模型

---

## 许可证

MIT License
