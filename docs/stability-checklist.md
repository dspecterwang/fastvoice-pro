# 稳定性清单（继承 FastVoice v1.5.8 教训）

> v1.5.8 共修复 4 个 P0 级别 race / 死锁 / 乱注入问题，本清单确保 v2.0 不重蹈覆辙。

---

## 1. 状态机相关

### 1.1 录音超时必须通知上层（v1.5.8 P0-1）

**教训**：超时监控线程在"流为 None"时只重置自身状态，不通知上层 → 状态机死锁。

**v2.0 应用**：
- LLM 超时也走 `_on_finalize` 路径
- 任何 worker 超时 → 强制状态机回 IDLE
- 不允许"静默失败"，必须 emit signal

### 1.2 状态转换必须经过合法性检查

**继承**：v1.5.8 已有 `_transition_state()` 合法性验证。

**v2.0 新增状态**：
- `INJECTED_RAW` ← `ASR_PROCESSING`
- `LLM_PROCESSING` ← `INJECTED_RAW`
- `IDLE` ← `LLM_PROCESSING`（任何完成路径）

---

## 2. 异步任务相关

### 2.1 长任务必须异步化（v1.5.8 P0-2）

**教训**：MarianMT 翻译在 Qt 主线程同步跑 0.5-2s → UI 卡死 + watchdog 误判。

**v2.0 应用**：
- LLM 推理用 `_llm_executor` 单 worker `ThreadPoolExecutor`
- worker 通过 Qt signal 回主线程
- shutdown 用 `executor.shutdown(wait=True, cancel_futures=True)`

### 2.2 三道防线防止退出乱注入（v1.5.8 P0-2）

| 防线 | 位置 | 检查 |
|------|------|------|
| 1 | submit 入口 | `_is_shutting_down` |
| 2 | 推理完成时 | `_is_shutting_down` + injector 全局关闭标志 |
| 3 | 主线程槽函数 | `_is_shutting_down` + session 匹配 + 用户活动 |

### 2.3 旧任务清理必须异步（v1.5.8 P0-3）

**教训**：`_stream_lock` 内同步 `stop() + close()` 会卡住主线程。

**v2.0 应用**：
- LLM 模型卸载也走后台线程
- 启动新会话时不阻塞主线程做清理

---

## 3. 键盘 / 注入相关

### 3.1 V 键 keycode 必须用 0x09（v1.5.1）

**教训**：用错 0x76 (F17) → 退出时连续输入 'v'。

**v2.0 应用**：直接复用 v1.5.8 `text_injector_macos.py`。

### 3.2 退出时禁用 Event Tap（v1.5.1）

**教训**：未禁用 → 退出后键盘事件仍触发回调 → 乱注入。

**v2.0 应用**：
```python
def stop(self):
    if self._tap:
        CGEventTapEnable(self._tap, False)
```

### 3.3 组合键必须设置 CGEventSetFlags（v1.5.1）

**教训**：Command+V 标志位缺失 → 快速松开输入单独 'V'。

**v2.0 应用**：直接复用 v1.5.8 实现。

### 3.4 注入器 cleanup 不发按键事件（v1.5.1）

**v2.0 应用**：cleanup 仅释放资源，不模拟按键。

---

## 4. 内存 / 资源相关

### 4.1 定期 GC（v1.2.1）

**v2.0 沿用**：每 50 次推理 `gc.collect()`。

### 4.2 内存监控

**v2.0 新增**：
- 系统内存占用 > 80% → 卸载 LLM，降级 v1.5.x 模式
- LLM 加载失败（OOM 等）→ 自动降级

### 4.3 资源释放顺序

```
1. listener.stop()        # CGEventTapEnable False
2. audio_capture.stop()
3. asr_worker.shutdown()
4. llm_worker.shutdown()  # 新增
5. llm_engine.unload()    # 新增（释放 LLM 内存）
6. injector.cleanup()     # 不发按键事件
7. QApplication.quit()
```

---

## 5. LLM 特有的稳定性约束（v2.0 新增）

### 5.1 LLM 输出必须经 safety 检查

| 规则 | 拒绝条件 |
|------|---------|
| length_check | output 长度 > input × 2.5 |
| digit_preservation | 输入数字消失 |
| english_term_preservation | 英文术语消失 |
| not_empty | 输出空 |
| no_meta_language | 含"好的/已为您" |
| no_repeated_generation | 同 5-gram 出现 ≥ 3 次 |

### 5.2 LLM 失败必须 fallback

```
LLM 失败/超时/safety 拒绝
  ↓
CT-Transformer + 正则
  ↓
保留原始 ASR 文字（绝不让用户看到空白）
```

### 5.3 LLM 推理硬超时

- 默认 3.0s
- 超时强制中断，走 fallback
- 不允许"等等就好了"心态

### 5.4 模型加载失败不阻塞启动

- LLM 模型懒加载（首次使用语音时后台加载）
- 加载失败 → 标记 `llm_disabled=True`，App 仍可用基础听写

---

## 6. 测试 checklist

完成开发后必须通过：

- [ ] 退出测试 50 次：0 次乱注入
- [ ] 状态机压力测试：连续按键 100 次无死锁
- [ ] 内存测试：连续推理 100 次内存增长 < 100MB
- [ ] LLM 失败注入测试：模拟超时/OOM/safety 拒绝，全部 fallback 成功
- [ ] 用户活动检测：LLM 跑期间打字 → 取消替换，不破坏用户输入
- [ ] App 切换测试：Mode 自动切换正确
- [ ] 长文本测试：> 200 字输入不截断不重复
- [ ] 数字保护测试：100 条含数字输入，0 次数字漂移
- [ ] 英文术语保护测试：100 条含术语输入，0 次术语漂移
