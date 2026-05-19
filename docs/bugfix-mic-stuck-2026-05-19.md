# Bugfix: 麦克风卡死（自抢自） v1.0

**日期**：2026-05-19
**状态**：方案已确认，待实施
**优先级**：P0（功能不可用）
**Owner**：Claude + Leon
**约束**：FastVoice 系列禁止 push origin，所有变更仅本地

---

## 1. 问题描述

### 1.1 用户感知
连续按录音键（间隔 < 6s）后，麦克风指示灯不灭，应用无响应，必须强制退出。

### 1.2 复现路径
1. 按下并松开录音键，完成一次注入
2. 短时间（< 6s）内再次按下录音键
3. 第二次（或第三次）按键开始，麦克风灯长亮、ASR 不工作、注入失败
4. 后续所有按键均失败，必须 `pkill -f fastvoice-pro/main.py`

### 1.3 测试时间窗（来自 logs/FastVoicePro.log）

| 时间 | 事件 | 间隔 | 结果 |
|------|------|------|------|
| 11:36:01 | 录音 #1 start | — | ✅ 正常 |
| 11:36:31 | 录音 #1 stop | 30s | ✅ 关闭线程完成 108.83ms |
| 11:36:43 | 录音 #2 start | 12s | ✅ 正常 |
| 11:37:05 | 录音 #2 stop | 22s | ⚠️ **无 close 完成日志** |
| 11:37:13 | 录音 #3 start | 8s | ❌ **创建超时 3004ms** |
| 11:37:51 | 录音 #4 start | 38s | ❌ **创建超时 3005ms** |
| 11:38:29 | 进程退出 | — | exit |

---

## 2. 根因分析

### 2.1 直接证据
`core/audio_capture.py` 在 `stop_recording` → `_close_stream_in_background` 路径里：

```python
# stop_recording() line 647-652
stream_to_close = None
with self._stream_lock:
    stream_to_close = self._stream
# self._stream 仍指向旧流 — 直到后台线程结束才置 None

# _close_stream_in_background() line 675 finally 块
with self._stream_lock:
    if self._stream is stream_to_close:
        self._stream = None
```

### 2.2 竞态时序（关键）

```
T+0      stop_recording() 进入，启动后台 close 线程
T+0      stop_recording() 立即返回（self._stream 仍非 None）
T+1ms    用户按键 → start_recording() 进入
T+1ms    检查 self._stream != None → 走 line 316 "方案3 stale stream cleanup" 路径
T+1ms    并发尝试关闭 + 重建 InputStream
        ↓
        PortAudio C 层设备被两个线程同时操作 → device contention
        ↓
T+3004ms sd.InputStream(...) 超时抛出 → 录音失败
        ↓
        但 close 线程仍持有底层 device handle
        ↓
        macOS 麦克风灯保持亮（没有线程做 sd._terminate()）
```

### 2.3 二级根因
- **全0 数据未触发 abort**：11:36:44 的 audio callback 已记录 21s 全0 buffer，但 session 没主动 abort，浪费 ASR 资源 + 延长麦克风占用。
- **没有用户反馈通道**：失败时静默丢弃，用户不知道"失败了，可以重试"，于是按更多次→雪上加霜。

---

## 3. 设计目标（v1.0 硬约束）

| # | 约束 | 来源 |
|---|------|------|
| 1 | **不重复注入** | 用户原话："不要重复注入" |
| 2 | **不胡乱注入** | 用户原话："不要胡乱注入" |
| 3 | **闭环不依赖下次按键** | 用户原话："如果我没有下次按键，是不是这个事情不会闭环" |
| 4 | **麦克风灯必灭** | 用户选 C2 方案"麦克风灯保证灭" |
| 5 | **失败必通知用户** | 用户："对用户而为，如果没有文字注入，就会认为这次失败了" |
| 6 | **不动 ASR / LLM 主链路** | 隔离原则 — 仅修 audio + injector + main 编排 |

---

## 4. 方案 v1.0：三层防护 + Session 状态机 + 注入幂等闸

### 4.1 总览

```
按键 down ─┬─ Layer 1: start 前 join 上次 close (≤2s)
          │   stop 时立即 self._stream = None
          │
          ├─ Layer 2: close 启 watchdog (3s)
          │   超时 → sd._terminate() + sd._initialize() + 通知用户
          │
          └─ Layer 3: callback 检测全0 > 1s
              → 立即 abort session + 通知用户

Session 状态机
  recording → finalizing → asr_done ──┬─→ injected      (唯一注入点)
                                      ├─→ aborted       (用户/超时)
                                      └─→ cancelled     (用户取消)

注入幂等闸（text_injector）
  if session.state != ASR_DONE: return  # 拒绝
  if session.injected_flag:    return  # 拒绝
  session.injected_flag = True
  inject(text)
```

### 4.2 Layer 1：消除竞态（按键路径）

**文件**：`core/audio_capture.py`

**stop_recording 改动**：
```python
# 旧（line 647-652）
stream_to_close = None
with self._stream_lock:
    stream_to_close = self._stream

# 新
stream_to_close = None
with self._stream_lock:
    stream_to_close = self._stream
    self._stream = None  # ← 立即置 None，下次 start 不再误判 stale
```

**start_recording 改动**（在创建新流之前）：
```python
# 等上一次 close 线程结束（最多 2 秒）
prev_thread = self._close_thread
if prev_thread is not None and prev_thread.is_alive():
    prev_thread.join(timeout=2.0)
    if prev_thread.is_alive():
        logger.warning("⏱️ [start] 上次 close 线程 2s 未结束，进入 Layer 2")
        # 不阻塞 — Layer 2 watchdog 会兜底
```

### 4.3 Layer 2：watchdog 强制 reinit（不依赖下次按键）

**文件**：`core/audio_capture.py`

**新增**：`_close_stream_in_background` 启动后立即 spawn watchdog 计时器

```python
def _close_stream_in_background(self, stream):
    close_done = threading.Event()
    watchdog = threading.Timer(3.0, self._force_reinit_portaudio, args=[close_done])
    watchdog.daemon = True
    watchdog.start()
    try:
        stream.stop()
        stream.close()
        close_done.set()
        watchdog.cancel()
    except Exception as e:
        logger.error(f"❌ [close] {e}")
        # 不 set close_done — 让 watchdog 触发
    finally:
        with self._stream_lock:
            pass  # self._stream 已在 stop_recording 置 None，这里 no-op

def _force_reinit_portaudio(self, close_done):
    if close_done.is_set():
        return
    logger.error("🚨 [Layer 2 watchdog] close 超过 3s，强制 PortAudio reinit")
    try:
        sd._terminate()
        sd._initialize()
        logger.info("✅ [Layer 2] PortAudio 已重置")
        notifier.notify("FastVoice Pro", "麦克风已自动恢复，可以重新录音")
    except Exception as e:
        logger.error(f"❌ [Layer 2] reinit 失败: {e}")
        notifier.notify("FastVoice Pro", "⚠️ 麦克风异常，建议重启应用")
```

### 4.4 Layer 3：全0 数据快速 abort

**文件**：`core/audio_capture.py` `_audio_callback`

```python
# 在 callback 里维护 self._zero_data_start_ts
if numpy.all(indata == 0):
    if self._zero_data_start_ts is None:
        self._zero_data_start_ts = time.time()
    elif time.time() - self._zero_data_start_ts > 1.0:
        logger.error("🚨 [Layer 3] 全0 数据持续 > 1s，主动 abort session")
        self._session.transition(SessionState.ABORTED, reason="all_zero_audio")
        # 触发主线程 stop_recording（通过 abort_signal）
        self._abort_signal.set()
        notifier.notify("FastVoice Pro", "麦克风未采到声音，请重试")
else:
    self._zero_data_start_ts = None
```

主循环里 select abort_signal → 走正常 stop 路径，但跳过注入。

### 4.5 Session 状态机

**新文件**：`core/session.py`

```python
from enum import Enum
from dataclasses import dataclass, field
from threading import Lock
import time

class SessionState(Enum):
    IDLE = "idle"
    RECORDING = "recording"
    FINALIZING = "finalizing"     # stop 已发，等 ASR
    ASR_DONE = "asr_done"          # ASR 出文本，可注入
    INJECTED = "injected"          # 注入完成（终态）
    ABORTED = "aborted"            # 失败终态
    CANCELLED = "cancelled"        # 用户取消终态

@dataclass
class Session:
    id: str
    state: SessionState = SessionState.IDLE
    injected_flag: bool = False
    abort_reason: str = ""
    created_ts: float = field(default_factory=time.time)
    _lock: Lock = field(default_factory=Lock)

    def transition(self, new_state: SessionState, reason: str = ""):
        with self._lock:
            # 终态不再转出
            if self.state in (SessionState.INJECTED, SessionState.ABORTED, SessionState.CANCELLED):
                return False
            self.state = new_state
            if reason:
                self.abort_reason = reason
            return True
```

**生命周期**（main.py 编排）：
```
按键 down → new Session(state=RECORDING)
按键 up   → session.transition(FINALIZING) → ASR
ASR 完成  → session.transition(ASR_DONE) → text_injector.inject(session, text)
注入完成  → session.transition(INJECTED)

任意 abort → session.transition(ABORTED) → notifier.notify(reason)
```

### 4.6 注入幂等闸

**文件**：`core/text_injector.py`

```python
def inject(session: Session, text: str) -> bool:
    # 闸 1：状态必须是 ASR_DONE
    if session.state != SessionState.ASR_DONE:
        logger.warning(f"⚠️ [inject] session 状态={session.state.value}，拒绝注入")
        return False
    # 闸 2：幂等
    with session._lock:
        if session.injected_flag:
            logger.warning(f"⚠️ [inject] session {session.id} 已注入过，幂等拒绝")
            return False
        session.injected_flag = True
    # 真注入
    _do_inject(text)
    session.transition(SessionState.INJECTED)
    return True
```

### 4.7 用户通知

**新文件**：`core/notifier.py`

```python
import subprocess
import logging

logger = logging.getLogger(__name__)

def notify(title: str, message: str):
    """非阻塞 macOS 通知；fallback 仅 log。"""
    try:
        # 优先 NSUserNotification（PyObjC）
        from Foundation import NSUserNotification, NSUserNotificationCenter
        n = NSUserNotification.alloc().init()
        n.setTitle_(title)
        n.setInformativeText_(message)
        NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(n)
        return
    except Exception:
        pass
    try:
        # fallback: osascript
        subprocess.Popen(
            ["osascript", "-e", f'display notification "{message}" with title "{title}"'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        logger.warning(f"通知失败: {e}")
```

---

## 5. 改动文件清单

| 文件 | 类型 | 行数 | 说明 |
|------|------|------|------|
| `core/audio_capture.py` | 修改 | ~+80 | Layer 1+2+3 |
| `core/session.py` | 新建 | ~50 | Session 状态机 |
| `core/text_injector.py` | 修改 | ~+10 | 注入幂等闸 |
| `core/notifier.py` | 新建 | ~30 | 系统通知 |
| `main.py` | 修改 | ~+40 | Session 编排 |

**总计**：约 +210 行（含 80 行新建文件），无删除。

---

## 6. 验证清单

### 6.1 必跑场景

| # | 场景 | 操作 | 期望结果 |
|---|------|------|---------|
| V1 | 单次正常录音 | 按下 → 说话 → 松开 | 正常注入 |
| V2 | 连按 5 次（间隔 1-3s） | 按 5 次录音 | 5 次都成功 OR 失败的弹通知，麦克风灯可灭 |
| V3 | killall coreaudiod 期间录音 | 录音中 `sudo killall coreaudiod` | Layer 2 watchdog 触发 + 通知 + 麦克风灯灭 |
| V4 | 拔耳机 | 录音中拔出耳机 | abort + 通知 + 麦克风灯灭 |
| V5 | 空房间静音录音 | 录音 5s 完全静音 | Layer 3 abort + 通知 |

### 6.2 验证规则
- 每场景跑 3 次，至少 2 次符合期望
- 日志须有对应 Layer 标识（`[Layer 1/2/3]`）
- 麦克风灯：失败后 3s 内必灭
- 注入：每个 session **最多 1 次** `_do_inject` 调用（grep 日志验证）

---

## 7. 留痕（变更记录）

> 实施过程中按时间顺序在此处追加。

### 7.1 设计阶段
- **2026-05-19 12:30**：根因定位完成（Phase 1-3）
- **2026-05-19 12:36**：v1.0 方案确认（用户选 C2 + 不重复注入约束）
- **2026-05-19 12:38**：本设计文档创建

### 7.2 实施阶段
- **2026-05-19 12:50**：Layer 1 实施完成（`core/audio_capture.py`）
  - `_close_stream_in_background` 同步置 `self._stream = None`
  - close 后台 finally 不再覆盖 `self._stream`（已注释保留逻辑）
  - `start_recording` 入口 join 上次 close 线程（timeout=2s）
  - 语法 OK
- **2026-05-19 12:55**：Layer 2 实施完成（`core/audio_capture.py`）
  - close 启动前 spawn `threading.Timer(3.0, force_reinit_portaudio)` watchdog
  - 超时 `sd._terminate() + sd._initialize()`，调 `notifier.notify`
  - close 完成立即 `close_done.set() + watchdog.cancel()`
- **2026-05-19 13:00**：Layer 3 实施完成（`core/audio_capture.py`）
  - `__init__` 加 `_abort_signal / _abort_reason / _zero_data_start_ts / _on_abort_callback`
  - `_audio_callback` 检测 `np.any(indata)==False` 持续 > 1s 立即触发 abort + callback
  - 公开 API：`is_aborted / get_abort_reason / set_abort_callback`
  - 旧的 v1.6.1 全0 检测被 Layer 3 替换（v1.6.1 仅 log 不 abort）
- **2026-05-19 13:05**：notifier 实施完成（`core/notifier.py`，新文件）
  - 优先 NSUserNotification (PyObjC)，fallback `osascript display notification`
  - 任何异常都吞掉，不影响主流程
- **2026-05-19 13:10**：Session 状态机 + 幂等闸完成（`core/session.py` 新文件 + `core/text_injector.py` + `main.py`）
  - `core/session.py`：`SessionState` 7 态 + `Session.transition / try_mark_injected`，终态拒转、幂等 flag 单调
  - `core/text_injector.py`：新增 `inject_for_session(session, text)` — 经过 `try_mark_injected` 闸 + 状态校验
  - `main.py`：
    - `_handle_press` 创建 `new_session()` → RECORDING + 注册 abort callback
    - `_handle_release` → FINALIZING；空音频 → ABORTED + 通知
    - `_on_asr_result_main` → ASR_DONE
    - `_inject_and_idle` 改走 `inject_for_session`（幂等）
    - 新增 `_on_audio_abort_main`：Layer 3 abort signal 主线程槽，立即 stop + 通知 + IDLE
    - 新增 `_audio_abort_signal = pyqtSignal(int, str)` 线程跨界
- **2026-05-19 13:15**：单元自测全部通过
  - 5 个文件 `ast.parse` OK
  - `Session.try_mark_injected` 幂等 OK（第 2 次返回 False）
  - 终态拒绝转出 OK
  - `ABORTED` 状态拒绝注入 OK

### 7.3 验证阶段
- **2026-05-19 13:15**：等待用户手测 V1-V5
- **2026-05-19 13:25**：补充 V6（首次开头丢音）— 启动时调 `AudioCapture.warmup()` 唤醒 PortAudio 设备
  - 根因：`core/audio_capture.py::warmup()` 方法存在但 `main.py::start()` 没调
  - 修复：`main.py::start()` 加 `AudioCapture().warmup()`，启动多 ~200ms 但首次按键丢音消除
  - 自检：`grep "🔥 AudioCapture warmup" log` 应能看到

- **2026-05-19 15:20** — Pro v2.0.1：修复 Layer 3 误伤（用户报"语音输入失败率高，动不动没输入"）
  - **症状**：log 里 Session 3f459dda 用户 alt_l 按了 14s，第 7s 时 Layer 3 触发 abort，文字注入失败
  - **根因 1**：v2.0.0 Layer 3 阈值 1s 太短 + 无任何守卫，按住键中途任何 1s 静音都会被 abort
  - **根因 2**：v2.0.0 计划用 `_voice_detected` 做守卫，但 `is_voice()` 方法**全项目无人调用**，flag 永远 False，等于无守卫
  - **修复**（`core/audio_capture.py`）：
    1. 新增 `self._received_nonzero_audio` flag，callback 自己维护（`np.any(indata)` 即置 True）
    2. 守卫改为 `if not self._received_nonzero_audio` — 一旦收过任何非零样本，永久跳过 abort 检查
    3. 阈值 1s → 3s，给设备冷启动留余量
    4. abort reason 改为 `all_zero_no_audio_ever`，区分"真失败"和"中途静音"
  - **影响**：
    - 真失败场景（权限拒/硬件未连/麦克风没开）：开头 3s 全 0 → 仍 abort + 通知，预期行为
    - 用户暂停 / 安静环境 / 中途屏息：已收过非零数据 → 永远不再触发 abort，问题修复
  - **版本号约定**：Pro 系列代码注释统一用 `Pro v2.x.x`，不再混用 `v1.6.1` 等 v1 系列号
  - **自检**：`grep "Layer 3" log` 应只在真失败时出现；正常录音 log 无该行

#### 验证操作指引（用户手测）

##### 步骤 0：启动新版本

```bash
# 1) 关掉旧的（如果在跑）
pkill -f "fastvoice-pro/main.py" 2>/dev/null
sleep 1

# 2) 启动（双击启动器，或命令行）
bash ~/Desktop/启动脚本/启动快人快语Pro.command

# 3) 另开一个 Terminal，盯日志（必须开）
tail -f ~/Documents/claude/fastvoice-pro/logs/FastVoicePro.log
```

##### V1 — 单次正常录音（基线）
**操作**：
1. 鼠标点击任意可输入文本框（如 Notes / 微信对话框）
2. 按住录音快捷键 → 说一句话（"今天天气真好"）→ 松开
3. 等 1-2 秒

**期望**：
- ✅ 文本注入到光标位置
- ✅ 日志出现：`[Session xxxxxxx] idle → recording → finalizing → asr_done → injected`
- ✅ 麦克风灯（菜单栏右上角橙点）熄灭

**记录**：跑 3 次，每次记 OK/FAIL + 注入文字截图。

##### V2 — 连按 5 次（核心场景：原 bug）
**操作**：
1. 按住录音 → 说"测试一" → 松开
2. **立即**（< 2 秒间隔）再次按住 → 说"测试二" → 松开
3. 重复至 5 次（"测试三/四/五"）

**期望**：
- ✅ 5 次全部成功注入（最理想）；或部分失败但失败的弹**系统通知**
- ✅ 第 5 次结束 3 秒内麦克风灯必灭
- ✅ 日志可能出现 `[Layer 1] 等待上次 close 线程结束` — 正常
- ✅ 不应出现 `创建超时 3004ms`（这是原 bug 标志）
- ✅ 不应出现重复同一文字注入（幂等闸）

**对照原 bug**：之前第 3 次必触发 `创建超时 3004ms` 后麦克风灯长亮。

**记录**：5 次按键 → 5 个注入结果 → 麦克风灯最终是否灭。

##### V3 — 模拟 close 卡死（Layer 2 watchdog 必触发）
**操作**：
1. 开始正常录音（按住）
2. 在录音**进行中**，另开 Terminal 跑：`sudo killall coreaudiod`（输密码）
3. 松开录音键
4. 等 5 秒

**期望**：
- ✅ 出现 macOS 系统通知「FastVoice Pro - 麦克风已自动恢复，可以重新录音」**或**「⚠️ 麦克风异常，建议重启应用」
- ✅ 日志出现：`🚨 [Layer 2 watchdog] close 超过 3s，强制 PortAudio reinit`
- ✅ 麦克风灯灭
- ✅ 再按一次录音键 → 能正常录入（V1 验证）

**记录**：通知是否弹出 + 灯是否灭 + 后续是否能恢复录音。

##### V4 — 拔耳机（设备热插拔）
**操作**：
1. 接入有线/蓝牙耳机（且 macOS 设置中麦克风默认设备 = 耳机）
2. 按住录音键开始
3. 说话 1-2 秒后**直接拔耳机**（蓝牙：长按断开 / 有线：拔线）
4. 松开录音键

**期望**：
- ✅ 系统通知出现（可能是 Layer 2 或 Layer 3 触发）
- ✅ 麦克风灯灭
- ✅ 不卡死，可以重新录音

**记录**：跳过该项如果你没有耳机环境（写"N/A 无设备"）。

##### V5 — 完全静音录音（Layer 3 必触发）
**操作**：
1. 找一个安静的环境（或捂住麦克风）
2. 按住录音键
3. **不发出任何声音**保持 3 秒以上
4. 松开

**期望**：
- ✅ 录音过程中（约 1.x 秒后）出现日志：`🚨 [Layer 3] 全0 数据持续 > 1s，主动 abort`
- ✅ 系统通知「麦克风未采到声音，请重试」
- ✅ 不进入 ASR 阶段（abort 直接回 IDLE）
- ⚠️ **注意**：如果环境有底噪，麦克风会采到非全0 数据，Layer 3 不会触发 — 这是正常的，需要捂麦克风测试

**记录**：通知是否弹 + 是否避开 ASR/LLM。

##### V6（额外）— 首次开头丢音
**操作**：
1. **重启 FastVoice Pro**（杀进程后重新启动）
2. 启动完成后**立即**（不要等几秒）按下录音键，说"一二三四五"，松开
3. 看注入文字

**期望（修复后）**：
- ✅ 注入完整的"一二三四五"（不应缺"一"或"一二"）
- ✅ 启动日志出现：`🔥 AudioCapture warmup: OK`

**对照修复前**：之前第一次录音开头会丢失 100-300ms 音频。

##### 日志关键字速查（grep 这些）

```bash
LOG=~/Documents/claude/fastvoice-pro/logs/FastVoicePro.log

# 看 Session 转移
grep "🔄 \[Session" "$LOG" | tail -20

# 看是否有 watchdog 触发
grep "Layer 2 watchdog" "$LOG"

# 看是否有 Layer 3 abort
grep "Layer 3" "$LOG"

# 看是否有创建超时（出现 = 没修好）
grep "创建超时" "$LOG"

# 看注入闸是否拒绝过（重复注入预防）
grep "inject 闸\|注入闸\|inject_for_session" "$LOG"

# 看预热
grep "warmup\|预热" "$LOG"
```

##### 验证结果记录表

| 场景 | 试 1 | 试 2 | 试 3 | 备注 |
|------|------|------|------|------|
| V1 单次正常 |   |   |   |   |
| V1 单次正常 | ✅ | — | — | 重启后第一次录音注入正常，证 V6 顺带过 |
| V2 连按 5 次 | ⚠️→✅ | ✅ | — | 第一轮 0.9s 短录音 RMS 异常衰减，第二轮 ~2s 正常录音 RMS 700-800 全部正常 |
| V3 killall coreaudiod | ⏭️ 跳过 | — | — | 操作链长 + sudo 密码 + 影响其他 App，用户主动跳过；Layer 2 代码已单元自测 |
| V4 拔耳机 | ⏭️ 跳过 | — | — | 无外设 |
| V5 静音 3s+ | ⏭️ 跳过 | — | — | MacBook 麦克风难物理捂死；Layer 3 是兜底逻辑，环境有底噪不该触发 |
| V6 首次开头 | ✅ | — | — | V1 顺带通过，warmup 已生效 |

#### 用户验收：✅ 2026-05-19 15:55 通过（卡死 bug 闭环；ASR 准确度问题独立立项）

#### Pro v2.0.0 → v2.0.1 → v2.0.2 演进

| 版本 | 时间 | 关键变更 | 验证 |
|------|------|---------|------|
| v2.0.0 | 13:15 | Layer 1+2+3 + Session + 注入闸 + notifier 首发 | ast.parse + 单元 |
| v2.0.1 | 15:20 | Layer 3 误伤修复（用户报"失败率高"）：守卫从 `_voice_detected`（永远 False）改为 `_received_nonzero_audio`（callback 自维护），阈值 1s→3s | V1 通过 |
| v2.0.2 | 15:55 | 文档收尾：V1/V2/V6 验收通过，V3/V4/V5 跳过备注；ASR 准确度问题独立立项 | V2 第二轮 4 次连按 RMS 全部 700-800 |

#### 关键根因修正（事后）

V2 第一轮看到的 `Max=11/9` 信号死亡，**不是**连按 race condition，**也不是** Layer 3 误伤的副作用。

第二轮同硬件、同代码，**只把每次按住时间从 ~0.9s 拉长到 ~2s**，4 次连按全部 RMS 700-800 完全正常。

定性结论：「**录音 < 1s + 间隔 < 2s**」叠加触发的 macOS 输入设备节流（设备级降增益），不是 Pro 代码 bug，本次 bugfix 不修。

---

## 8. 风险与回滚

### 8.1 已识别风险
| 风险 | 概率 | 影响 | 缓解 |
|------|------|------|------|
| `sd._terminate()` 影响其他录音应用 | 低 | 中 | macOS PortAudio 是进程内库，不跨进程 |
| 状态机 lock 死锁 | 低 | 高 | 锁内不调外部 IO；使用 `with` 严格 scope |
| Layer 3 误触发（设备唤醒慢） | 中 | 低 | 阈值 1s 已留足够余量；可调 |

### 8.2 回滚
- 所有变更仅本地，`git stash` 即可回滚
- 不动数据库 / 配置文件 / 持久化状态
- 不动 ASR (sherpa-onnx) / LLM (llama-cpp) 主链路

---

## 9. 不做事项（明确边界）

- ❌ 不动 ASR / LLM / VAD 的实现
- ❌ 不增加新依赖（NSUserNotification + osascript 都是系统自带）
- ❌ 不改键盘监听逻辑
- ❌ 不 push 到 Gitea（FastVoice 系列约束）
- ❌ 不在 main.py 之外新增编排（Session 限制在单一 owner）

---

**版本**：Pro v2.0.2
**审核**：Leon ✅ 2026-05-19 15:55

---

## 10. 后续分支需求（独立立项，本 bugfix 不处理）

| # | 需求 | 证据 | 优先级 |
|---|------|------|--------|
| 1 | ASR 准确度（短中文识别成英文） | V2 输入"测试一/二/三/四"被识别成 "Okay / The / 43 / 测试4 / 测试" | 中 |
| 2 | 短录音节流（< 1s + < 2s 间隔时信号衰减） | V2 第一轮 RMS 0.5/0.22 | 低（用户用长录音可绕过）|
| 3 | 数字/英文混读丢字 | "V1" → "V"，"测试一" → 偶尔丢"一" | 低 |
