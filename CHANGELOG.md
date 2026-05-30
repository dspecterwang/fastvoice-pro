# Changelog

## [Pro v2.0.6] - 2026-05-22

### 修复
- **PortAudio 死锁后无法在进程内恢复 → 触发自重启**：`core/restart_guard.py`（新）+ `main.py` + `core/audio_capture.py`
  - 现象（2026-05-22 09:10 日志）：v2.0.5 的 watchdog 正确识别了 deadlock
    并标 `_PA_UNHEALTHY`，但 `_try_reinit_portaudio_with_timeout(5s)` 永远超时
    （`sd._terminate()` 自己也要拿被卡住 `stream.stop()` 持有的同一把 PortAudio
    C 层 mutex）。后续按键 fail-fast 不再卡 3s，但用户仍然必须**手动重启**才能继续录音
  - 根因：PortAudio 在 macOS 的 `PaMacCore_BlockedTask` 一旦死锁，进程内**任何**
    reinit 都拿不到锁。这不是代码 bug，是 PortAudio 的固有行为
  - 修复：新增 `core/restart_guard.py` 进程级自愈
    - `_handle_press` 检测到 `start_recording()` 失败 + `_is_portaudio_unhealthy()` 为真
    - 写 marker 到 `storage/.restart_marker.json`（含 reason / ts / pid_old）
    - 通知用户「麦克风死锁，应用正在自动重启…」
    - 删 pid file（避免新进程被单实例锁挡住）
    - `os.execv(sys.executable, [sys.executable] + sys.argv)` 原地替换进程映像
    - py2app bundle 下 `sys.executable` 指向 bundle 内 python，行为等价
  - 启动早期 `consume_restart_marker()`：检测 marker → 读后立即删 → 1.5s 后通知
    用户「✅ 麦克风已恢复」（marker 60s TTL 防 stale）
  - 清理重复通知：audio_capture 里 unhealthy / close_hang_3s 不再单独 notify，
    统一由 main.py 触发自重启时通知
  - 设计哲学（继承 fastvoice v1.5.7/v1.5.8）：**小手术、不换器官**
    - 不引入子进程 IPC（py2app 打包路线不熟，风险大）
    - 不迁移到 AVAudioEngine（沉淀的 abandoned/late_stream/daemon-close 经验全废）
    - 进程自重启 = 用户感知 ≈ 一次闪烁，零代码爆炸

## [Pro v2.0.5] - 2026-05-21

### 修复
- **PortAudio 死锁后无法恢复**：`core/audio_capture.py`
  - 现象（2026-05-21 09:29 日志）：第 11 次录音 `_close_stream_in_background` 触发 3s
    watchdog → 调 `sd._terminate()` 试图重置 PortAudio → watchdog 自己卡死
    （因为 `_terminate` 也走 PortAudio C 层互斥锁，跟还没退出的 `stream.stop()`
    抢同一把锁），日志里**没有** `✅ PortAudio 已重置` 也没有 `❌ reinit 失败`
    —— reinit 函数压根没返回。后续每次按 alt 都踩 3s 创建超时
  - 多实例放大问题：`main.py:362` 每次按键 `self.audio_capture = AudioCapture()`
    新实例，旧实例的 `_close_thread` 状态对新实例不可见 → Layer 1 的 close-join
    形同虚设
  - 修复 1：模块级 PortAudio 健康状态 `_PA_UNHEALTHY` + `_PA_LAST_CLOSE_THREAD`
    跨实例共享。`start_recording` 入口先检查 unhealthy → fail-fast，避免反复
    踩 3s 创建超时
  - 修复 2：`_try_reinit_portaudio_with_timeout(timeout=5.0)` 把
    `sd._terminate/_initialize` 跑在独立线程，主调用方等 5s。即使 reinit 永远
    回不来，也不会拖死 watchdog Timer 线程
  - 修复 3：创建超时也走 unhealthy 标记 + 尝试 reinit，救得活就清 unhealthy；
    救不活则通知用户"麦克风死锁，请重启应用"
  - 验证：模块级 mark/reinit 函数冒烟测试通过

## [Pro v2.0.4] - 2026-05-20

### 修复
- **tail-grace 算法优化**：`core/audio_capture.py::stop_recording`
  - v2.0.3 原方案"等 callback 静默 ≥60ms"在 stream.stop() 还没调时
    callback 持续触发，条件永远不满足，每次跑满 300ms 兜底拖慢响应
  - 改为直接对比 buffer 累积时长 vs 按键时长：buffer 追上即停（50ms tolerance）
  - 失败路径（callback 从未触发）立即跳过，不再浪费 300ms
  - 单测 4 场景：buffer 已追上 / 滞后 200ms / callback 0 次 / 永远追不上
- **audio_duration 日志计算错误**：之前用 `len(audio_buffer) * VAD_FRAME_DURATION_MS / 1000`
  误把 chunk 当 VAD 30ms 帧，日志显示音频时长虚高 ~30 倍（5.34s → 显示 170s）
  - 改为 `total_bytes / (sample_rate * 2)`，按 int16 真实计算

## [Pro v2.0.3] - 2026-05-20

### 修复
- **尾音丢失（中文最后 1-2 字缺失）**：`core/audio_capture.py::stop_recording`
  - 根因：松开按键瞬间立刻禁用 callback + 拷贝 buffer，PortAudio 硬件 buffer 内
    in-flight 的最后 ~200ms 音频还没经 callback 送达就被丢弃
  - 证据：日志显示 5 次连续录音"音频时长比按键时长短 140-240ms"
  - 修复：禁 callback 前加 tail-grace 自适应等待（v2.0.4 进一步优化）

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
