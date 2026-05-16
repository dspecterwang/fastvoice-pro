# core/hotkey_manager.py
# 全局快捷键监听模块 (v1.4.0 - PyObjC 原生，移除 pynput)

import logging
import threading
import time
from enum import Enum
from typing import Callable, Dict, Optional, Set

from config import IS_MACOS

logger = logging.getLogger(__name__)

# v1.4.0: 仅在 macOS 上使用 PyObjC
if IS_MACOS:
    try:
        from core.pyobjc_keyboard_listener import PyObjCKeyboardListener
        PYOBJC_AVAILABLE = True
    except ImportError:
        PYOBJC_AVAILABLE = False
        logger.warning("PyObjC 不可用，macOS 快捷键监听将不可用")
else:
    PYOBJC_AVAILABLE = False
    logger.warning("快捷键监听当前仅支持 macOS")


class HotkeyAction(Enum):
    """快捷键动作类型"""
    VOICE_INPUT_PRESS = "voice_input_press"      # 语音输入按键按下
    VOICE_INPUT_RELEASE = "voice_input_release"  # 语音输入按键释放
    QUICK_TRANSLATE_PRESS = "quick_translate_press"      # 翻译按键按下
    QUICK_TRANSLATE_RELEASE = "quick_translate_release"  # 翻译按键释放


class HotkeyState(Enum):
    """快捷键状态机 - 支持两种触发模式"""
    # 通用状态
    IDLE = "idle"                                          # 空闲

    # 一次按键模式（语音输入 - Option键）
    VOICE_RECORDING = "voice_recording"                    # 语音输入录音中（一次按键）
    VOICE_TAIL_COLLECTING = "voice_tail_collecting"        # 语音输入尾音收集中

    # 双击+长按+延迟尾音模式（翻译 - Command键）
    WAIT_FIRST_RELEASE = "wait_first_release"              # 等待第一次快速释放
    WAIT_SECOND_KEY = "wait_second_key"                    # 等待第二次按键
    WAIT_LONG_PRESS = "wait_long_press"                    # 等待长按确认
    TRANSLATE_RECORDING = "translate_recording"            # 翻译录音中
    TRANSLATE_TAIL_COLLECTING = "translate_tail_collecting" # 翻译尾音收集中


class HotkeyManager:
    """
    全局快捷键管理器 (v1.4.0 - PyObjC 原生)

    功能:
    - macOS 全局快捷键监听 (使用 PyObjC)
    - 两种触发模式：
      * 一次按键模式：按下开始录音，松开停止（用于语音输入）
      * 双击+长按+延迟尾音：防误触的精确触发（用于翻译）
    - 状态机管理 (IDLE → RECORDING → IDLE)
    - 防抖机制 (50ms)
    - 幂等性保证 (重复keydown忽略)
    - Watchdog 超时保护 (30秒强制回IDLE)
    - Listener 功能测试（检测静默失效）

    v1.4.0 改进:
    - 完全使用 PyObjC 原生按键监听
    - 移除 pynput 依赖
    - 更好的性能和稳定性

    触发模式:
    - 语音输入（Option键）: 一次按键，按下开始录音，松开停止
    - 快速翻译（Command键）: 双击+长按+延迟尾音，防止误触
    """

    # 防抖时间 (毫秒)
    DEBOUNCE_MS = 50

    # ========== 双击+长按+延迟尾音参数 ==========
    # 第一次按键：快速释放阈值（毫秒）
    FIRST_RELEASE_TIMEOUT = 300  # 第一次按键必须在 300ms 内释放（从150ms增加到300ms）

    # 两次按键间隔阈值（毫秒）
    DOUBLE_CLICK_INTERVAL = 800  # 两次按键间隔不能超过 800ms（从500ms增加到800ms）

    # 长按确认阈值（毫秒）
    LONG_PRESS_THRESHOLD = 300   # 第二次按键必须按住 > 300ms（从350ms减少到300ms）

    # 尾音收集延迟（毫秒）
    TAIL_SOUND_DELAY = 200        # 松开后延迟 200ms 收集尾音

    # Watchdog 超时 (秒) - 防止卡死
    WATCHDOG_TIMEOUT_S = 30

    # Listener 健康检查间隔 (秒) - 优化：减少频繁检查
    LISTENER_HEALTH_CHECK_INTERVAL = 60

    # Listener 事件超时阈值 (秒) - 优化：增加超时时间，减少误报
    LISTENER_EVENT_TIMEOUT_S = 300

    def __init__(self):
        # v1.4.0: 仅使用 PyObjC 监听器
        self._listener: Optional[PyObjCKeyboardListener] = None
        self._listener_type: str = "none"  # "pyobjc" or "none"
        self._callbacks: Dict[HotkeyAction, Callable] = {}
        self._hotkeys: Dict[str, Set[str]] = {}
        self._lock = threading.Lock()

        # v1.4.2: 快捷键触发模式配置
        self._voice_mode: str = "single_press"  # 语音输入触发模式
        self._translate_mode: str = "double_press"  # 翻译触发模式

        # 当前按下的所有按键
        self._pressed_keys: Set[str] = set()

        # P0 重构: 状态机替代布尔标志
        self._state = HotkeyState.IDLE
        # 使用 RLock 而不是 Lock，允许在同一线程中多次获取
        self._state_lock = threading.RLock()

        # P0: 防抖 - 记录最后一次 keydown 时间
        self._last_keydown_time: Dict[str, float] = {}

        # P0: Watchdog - 超时强制回 IDLE
        self._last_activity_time: Optional[float] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self._watchdog_running = False
        # 用 Event 替代 sleep，stop 时立即唤醒，避免最长 1s 关停延迟
        self._watchdog_stop_event = threading.Event()
        self._watchdog_loop_count: int = 0  # Watchdog 循环计数器
        self._watchdog_last_heartbeat: float = 0.0  # Watchdog 上次心跳时间

        # 按键事件时间跟踪 - 检测 listener 静默失效
        self._last_key_event_time: float = time.time()  # 上次收到任何按键事件的时间

        # Listener 重启锁 - 防止并发重启
        self._restart_lock = threading.Lock()
        self._is_restarting: bool = False  # 是否正在重启中

        # ========== 双击+长按+延迟尾音状态跟踪（仅用于翻译模式） ==========
        self._first_keydown_time: Optional[float] = None   # 第一次按键按下时间
        self._first_keyup_time: Optional[float] = None     # 第一次按键释放时间
        self._second_keydown_time: Optional[float] = None  # 第二次按键按下时间
        self._tail_timer: Optional[threading.Timer] = None  # 尾音延迟定时器

        # ========== 定时器管理 ==========
        self._active_timers: list = []  # 跟踪所有活跃的定时器，确保正确清理

        logger.info("快捷键管理器初始化完成 (支持两种触发模式：一次按键 + 双击+长按)")

    def register_callback(self, action: HotkeyAction, callback: Callable) -> None:
        """
        注册快捷键动作回调

        Args:
            action: 动作类型
            callback: 回调函数
        """
        with self._lock:
            self._callbacks[action] = callback
            logger.debug(f"注册回调: {action.value}")

    def parse_hotkey(self, hotkey_str: str) -> Set[str]:
        """
        解析快捷键字符串为键的字符串集合

        支持格式:
        - "fn" (macOS)
        - "ctrl+shift+t"
        - "right_ctrl"
        - "cmd+space" (macOS)

        Args:
            hotkey_str: 快捷键字符串

        Returns:
            键的字符串集合
        """
        if not hotkey_str:
            return set()

        parts = hotkey_str.lower().replace(" ", "").split("+")
        keys = set()

        for part in parts:
            key_str = self._parse_key_part(part)
            if key_str:
                keys.add(key_str)

        return keys

    def _parse_key_part(self, part: str) -> Optional[str]:
        """
        解析单个按键，返回字符串表示

        v1.4.0: PyObjC 可以正确识别左右修饰键
        """
        # 特殊功能键
        if part == "fn":
            # Fn 键映射替代方案
            # macOS: 使用 Option/Command，Windows: 使用 Right Ctrl
            if IS_MACOS:
                return "alt_l"
            return "ctrl_r"

        # ========== 左侧修饰键 ==========
        if part in ["left_ctrl", "ctrl", "control"]:
            return "ctrl_l"
        if part in ["left_alt", "alt", "option"]:
            return "alt_l"
        if part in ["left_shift", "shift"]:
            return "shift_l"
        if part in ["left_cmd", "left_command", "cmd", "command", "win", "windows"]:
            # v1.4.0: PyObjC 可以正确识别左右 Command 键
            return "cmd"

        # ========== 右侧修饰键 ==========
        if part in ["right_ctrl"]:
            return "ctrl_r"
        if part in ["right_alt", "right_option"]:
            return "alt_r"
        if part in ["right_shift"]:
            return "shift_r"
        if part in ["right_cmd", "right_command"]:
            # v1.4.0: PyObjC 可以正确识别左右 Command 键
            return "cmd"

        # 字母和数字 - 直接返回字符
        if len(part) == 1:
            return f"char_{part}"

        # 功能键
        special_keys = {
            "space": "space",
            "tab": "tab",
            "enter": "enter",
            "return": "enter",
            "esc": "esc",
            "escape": "esc",
            "up": "up",
            "down": "down",
            "left": "left",
            "right": "right",
            "home": "home",
            "end": "end",
            "delete": "delete",
            "backspace": "backspace",
            "caps_lock": "caps_lock",
            "f1": "f1",
            "f2": "f2",
            "f3": "f3",
            "f4": "f4",
            "f5": "f5",
            "f6": "f6",
            "f7": "f7",
            "f8": "f8",
            "f9": "f9",
            "f10": "f10",
            "f11": "f11",
            "f12": "f12",
        }

        return special_keys.get(part)

    def set_hotkey(self, name: str, hotkey_str: str) -> bool:
        """
        设置快捷键

        Args:
            name: 快捷键名称 ("voice_input" 或 "quick_translate")
            hotkey_str: 快捷键字符串

        Returns:
            是否设置成功
        """
        keys = self.parse_hotkey(hotkey_str)
        if not keys:
            logger.warning(f"快捷键解析失败: {hotkey_str}")
            return False

        self._hotkeys[name] = keys
        logger.info(f"🔧 [快捷键设置] {name} = '{hotkey_str}' → 解析为: {keys}")
        return True

    def _match_hotkey(self, name: str, pressed_keys: Set[str]) -> bool:
        """
        检查当前按键是否匹配快捷键

        完全根据配置判断，不做任何特殊处理
        """
        if name not in self._hotkeys:
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug("⚠️ [快捷键匹配] %s 未在 _hotkeys 中", name)
            return False

        configured_keys = self._hotkeys[name]
        result = configured_keys == pressed_keys
        # 热路径：每次按键事件都会跑，避免 f-string 在 INFO/WARNING 级别下被求值
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "🔍 [快捷键匹配] %s: configured=%s, pressed=%s, match=%s",
                name, configured_keys, pressed_keys, result
            )
        return result

    def start(self, voice_input_hotkey: str, translate_hotkey: str,
              voice_mode: str = "single_press", translate_mode: str = "double_press") -> bool:
        """
        启动快捷键监听

        v1.4.2: 新增模式参数，支持动态配置触发方式

        Args:
            voice_input_hotkey: 语音输入快捷键
            translate_hotkey: 翻译快捷键（可为空字符串）
            voice_mode: 语音输入触发模式 ("single_press" | "double_press")
            translate_mode: 翻译触发模式 ("single_press" | "double_press")

        Returns:
            是否启动成功
        """
        # 保存模式配置（用于状态机判断）
        self._voice_mode = voice_mode
        self._translate_mode = translate_mode
        logger.info(f"快捷键模式配置: voice={voice_mode}, translate={translate_mode}")

        # 检查平台支持
        if not IS_MACOS:
            logger.error("快捷键监听当前仅支持 macOS")
            return False

        if not PYOBJC_AVAILABLE:
            logger.error("PyObjC 不可用，无法启动快捷键监听")
            return False

        # 设置快捷键
        if not self.set_hotkey("voice_input", voice_input_hotkey):
            return False
        # 翻译快捷键可以为空（不使用翻译功能）
        if translate_hotkey and not self.set_hotkey("quick_translate", translate_hotkey):
            return False

        # 启动监听器
        if self._listener is not None:
            logger.warning("快捷键监听器已在运行")
            return True

        try:
            # v1.4.0: 启动 watchdog
            self._start_watchdog()

            # 启动 PyObjC 原生监听器
            return self._start_pyobjc_listener()

        except Exception as e:
            logger.error(f"启动快捷键监听器失败: {e}")
            return False

    def _start_pyobjc_listener(self) -> bool:
        """
        启动 PyObjC 原生监听器（仅 macOS）

        Returns:
            是否启动成功
        """
        try:
            from core.pyobjc_keyboard_listener import PyObjCKeyboardListener

            logger.info("正在启动 PyObjC 原生监听器...")
            self._listener = PyObjCKeyboardListener(
                on_press=self._on_press,
                on_release=self._on_release,
            )

            success = self._listener.start()
            if success:
                stats = self._listener.get_stats()
                logger.info(f"✓ PyObjC 监听器已启动 (耗时: {stats['startup_time_ms']:.2f}ms)")
                self._listener_type = "pyobjc"  # 标记使用 PyObjC
            else:
                self._listener = None  # 清理，准备 fallback

            return success

        except ImportError as e:
            logger.warning(f"PyObjC 监听器导入失败: {e}")
            return False
        except Exception as e:
            logger.error(f"PyObjC 监听器启动失败: {e}")
            return False

    def stop(self) -> None:
        """停止快捷键监听"""
        # P0: 停止 watchdog
        self._stop_watchdog()

        if self._listener:
            self._listener.stop()
            self._listener = None
            self._listener_type = "none"  # 重置监听器类型
            logger.info("快捷键监听器已停止")

    def clear_pressed_keys(self) -> None:
        """
        清空已按下的按键集合

        用于修复按键状态不同步问题，例如在 PyQt6 窗口事件后
        """
        with self._state_lock:
            if self._pressed_keys:
                logger.info(f"清空按键状态: {self._pressed_keys}")
                self._pressed_keys.clear()
                # P0: 重置状态到 IDLE
                self._reset_state()

    def reconfigure(
        self,
        voice_input_hotkey: str,
        translate_hotkey: str,
        voice_mode: str = "single_press",
        translate_mode: str = "double_press"
    ) -> bool:
        """
        重新配置快捷键（v1.4.2 新增）

        用于在不重启应用的情况下更改快捷键配置

        Args:
            voice_input_hotkey: 新的语音输入快捷键
            translate_hotkey: 新的翻译快捷键
            voice_mode: 语音输入触发模式
            translate_mode: 翻译触发模式

        Returns:
            是否重新配置成功
        """
        logger.info(f"重新配置快捷键: voice={voice_input_hotkey}({voice_mode}), "
                    f"translate={translate_hotkey}({translate_mode})")

        # 保存回调函数
        old_callbacks = self._callbacks.copy()

        # 停止当前监听
        self.stop()

        # 等待资源释放
        time.sleep(0.2)

        # 重新启动（使用保存的回调）
        if not self.start(voice_input_hotkey, translate_hotkey, voice_mode, translate_mode):
            logger.error("重新配置快捷键失败")

            # 恢复回调（以防需要重试）
            self._callbacks = old_callbacks
            return False

        logger.info("快捷键重新配置成功")
        return True

    def _start_watchdog(self) -> None:
        """启动 watchdog 线程 - P0 重构"""
        self._watchdog_running = True
        self._watchdog_stop_event.clear()
        self._last_activity_time = time.time()
        self._watchdog_loop_count = 0  # 添加循环计数器
        self._watchdog_last_heartbeat = time.time()  # 上次心跳时间

        def watchdog_loop():
            last_listener_check = time.time()

            while self._watchdog_running:
                try:
                    # wait(1) 替代 sleep(1)：stop 时 Event.set() 立即唤醒
                    if self._watchdog_stop_event.wait(timeout=1.0):
                        break
                    self._watchdog_loop_count += 1
                    self._watchdog_last_heartbeat = time.time()  # 更新心跳时间

                    current_time = time.time()

                    # 每 60 秒输出一次心跳日志 - 使用 lazy logging
                    if self._watchdog_loop_count % 60 == 0:
                        listener_alive = False
                        if self._listener:
                            try:
                                listener_alive = self._listener.is_alive()
                            except:
                                listener_alive = False

                        # 尝试获取 PyObjC 监听器的详细诊断报告
                        diagnostics = ""
                        if listener_alive and hasattr(self._listener, 'get_diagnostics_report'):
                            try:
                                diagnostics = " | " + self._listener.get_diagnostics_report()
                            except Exception as e:
                                diagnostics = f" | 诊断获取失败: {e}"

                        # 使用 lazy logging 避免字符串累积
                        logger.info("Watchdog %ds | Listener:%s%s",
                                   self._watchdog_loop_count,
                                   '✓' if listener_alive else '✗',
                                   diagnostics)

                    # 定期检查 listener 健康状态
                    if current_time - last_listener_check > self.LISTENER_HEALTH_CHECK_INTERVAL:
                        last_listener_check = current_time

                        if self._listener:
                            try:
                                is_alive = self._listener.is_alive()

                                if not is_alive:
                                    logger.error("❌ Listener 线程已死亡！尝试重启...")
                                    import threading
                                    restart_thread = threading.Thread(
                                        target=self._restart_listener,
                                        daemon=True,
                                        name="ListenerRestart"
                                    )
                                    restart_thread.start()
                                else:
                                    # v1.4.1: 增强事件超时检测
                                    time_since_last_key_event = current_time - self._last_key_event_time

                                    if time_since_last_key_event > self.LISTENER_EVENT_TIMEOUT_S:
                                        logger.warning(
                                            f"⚠️ Listener 可能已失效（距上次按键事件: {time_since_last_key_event:.0f}秒），"
                                            f"尝试重启..."
                                        )
                                        import threading
                                        restart_thread = threading.Thread(
                                            target=self._restart_listener,
                                            daemon=True,
                                            name="ListenerRestart"
                                        )
                                        restart_thread.start()
                                    else:
                                        # 正常情况下，定期输出状态信息
                                        logger.debug(f"Listener 状态: 正常 (距上次按键: {time_since_last_key_event:.0f}秒)")

                            except Exception as e:
                                logger.error(f"❌ 检查 listener 状态失败: {e}")

                    # 检查状态锁
                    with self._state_lock:
                        if self._state == HotkeyState.IDLE:
                            self._last_activity_time = current_time
                            continue

                        # ========== 智能超时策略 ==========
                        # 根据状态特性使用不同的超时检测方式

                        # 1. 录音状态：使用按键事件时间（允许长录音，但检测listener失效）
                        if self._state in [HotkeyState.VOICE_RECORDING, HotkeyState.TRANSLATE_RECORDING]:
                            # 检查是否有按键事件（不检查状态转换活动）
                            time_since_last_key = current_time - self._last_key_event_time
                            if time_since_last_key > self.WATCHDOG_TIMEOUT_S:
                                logger.warning(
                                    f"Listener 可能已失效（{time_since_last_key:.1f}s 无按键事件），"
                                    f"强制重置状态 (当前: {self._state.value})"
                                )
                                self._reset_state()
                            # 录音状态下，只要按键事件正常，就不触发状态转换超时
                            continue

                        # 2. 尾音收集状态：已有Timer保护，不需要额外的watchdog
                        if self._state in [HotkeyState.VOICE_TAIL_COLLECTING, HotkeyState.TRANSLATE_TAIL_COLLECTING]:
                            # 这些状态有200ms定时器会自动转换，跳过watchdog检查
                            continue

                        # 3. 过渡状态（WAIT_*）：使用状态转换时间（严格超时保护）
                        # 这些状态应该快速转换，如果卡住说明状态机有问题
                        elapsed = current_time - self._last_activity_time
                        if elapsed > self.WATCHDOG_TIMEOUT_S:
                            logger.warning(
                                f"过渡状态超时（{elapsed:.1f}s 无活动），"
                                f"强制重置状态 (当前: {self._state.value})"
                            )
                            self._reset_state()
                except Exception as e:
                    logger.error(f"❌ Watchdog 循环异常: {e}，继续运行")

        self._watchdog_thread = threading.Thread(
            target=watchdog_loop,
            daemon=True,
            name="HotkeyWatchdog"
        )
        self._watchdog_thread.start()
        logger.info("Watchdog 已启动 (超时: %ds, Listener检查: %ds, 心跳日志: 每60s)",
                   self.WATCHDOG_TIMEOUT_S, self.LISTENER_HEALTH_CHECK_INTERVAL)

    def is_watchdog_alive(self) -> bool:
        """
        检查 watchdog 是否还在运行

        Returns:
            True 如果 watchdog 最近有心跳（2秒内有更新）
        """
        if not hasattr(self, '_watchdog_last_heartbeat'):
            return False
        return (time.time() - self._watchdog_last_heartbeat) < 2.0

    def get_listener_status(self) -> dict:
        """
        获取 listener 详细状态

        Returns:
            包含 listener 状态信息的字典
        """
        status = {
            "listener_exists": self._listener is not None,
            "thread_alive": False,
            "seconds_since_last_key_event": 0.0,
            "total_keys_detected": len(self._last_keydown_time),
        }

        if self._listener:
            try:
                status["thread_alive"] = self._listener.is_alive()
            except:
                status["thread_alive"] = False

        status["seconds_since_last_key_event"] = time.time() - self._last_key_event_time

        # 判断是否静默失效
        if status["thread_alive"]:
            if status["seconds_since_last_key_event"] > 300:  # 5 分钟
                status["health"] = "可能已静默失效"
            elif status["seconds_since_last_key_event"] > 60:  # 1 分钟
                status["health"] = "可能闲置中"
            else:
                status["health"] = "正常"
        else:
            status["health"] = "已死亡"

        return status

    def _stop_watchdog(self) -> None:
        """停止 watchdog 线程"""
        self._watchdog_running = False
        # 唤醒在 wait() 中阻塞的 watchdog，避免最长 1s 退出延迟
        self._watchdog_stop_event.set()
        if self._watchdog_thread:
            self._watchdog_thread = None
            logger.info("Watchdog 已停止")

    def _restart_listener(self) -> bool:
        """
        重启 PyObjC listener（带重试机制）

        当检测到 listener 线程死亡时调用此方法尝试恢复

        v1.5.4 改进：先尝试重新启用 Event Tap，如果失败才完全重启

        Returns:
            是否重启成功
        """
        # 检查是否已在重启中
        if not self._restart_lock.acquire(blocking=False):
            logger.warning("Listener 已在重启中，跳过本次重启请求")
            return False

        try:
            self._is_restarting = True
            max_retries = 3
            retry_delay = 1.0  # 秒

            # v1.5.4: 第一步，尝试重新启用 Event Tap（不重启 listener）
            if self._listener and self._listener.is_alive():
                logger.info("检测到 listener 存活，尝试重新启用 Event Tap...")
                if hasattr(self._listener, 'reenable_tap'):
                    if self._listener.reenable_tap():
                        logger.info("✅ Event Tap 重新启用成功，无需重启 listener")
                        return True
                    else:
                        logger.warning("⚠️ Event Tap 重新启用失败，将完全重启 listener")
                else:
                    logger.warning("⚠️ Listener 不支持 reenable_tap() 方法，将完全重启 listener")

            # 第二步，完全重启 listener
            for attempt in range(1, max_retries + 1):
                try:
                    logger.warning(f"开始重启 PyObjC listener... (尝试 {attempt}/{max_retries})")

                    # 保存当前快捷键配置
                    voice_hotkey = self._hotkeys.get("voice_input", set())
                    translate_hotkey = self._hotkeys.get("quick_translate", set())

                    # 处理旧 listener
                    if self._listener:
                        try:
                            is_alive = self._listener.is_alive()
                        except Exception:
                            is_alive = False

                        if is_alive:
                            # 尝试停止旧 listener
                            try:
                                self._listener.stop()
                                logger.debug("旧 listener 已停止")
                            except Exception as e:
                                logger.debug(f"停止旧 listener 时出错: {e}")
                        else:
                            logger.debug("旧 listener 已死亡，无需停止")

                        self._listener = None

                    # 等待资源释放
                    time.sleep(0.5)

                    # 创建新 PyObjC listener
                    self._listener = PyObjCKeyboardListener(
                        on_press=self._on_press,
                        on_release=self._on_release,
                    )

                    success = self._listener.start()
                    if not success:
                        if attempt < max_retries:
                            logger.warning(f"PyObjC Listener 重启失败（第 {attempt} 次），{retry_delay} 秒后重试...")
                            time.sleep(retry_delay)
                            continue
                        else:
                            logger.error("❌ PyObjC Listener 重启失败（已达最大重试次数）")
                            return False

                    # 重启成功后，重置状态和按键追踪
                    logger.info("重置状态机和按键追踪...")
                    self._state = HotkeyState.IDLE
                    self._last_activity_time = time.time()
                    self._last_key_event_time = time.time()
                    self._last_keydown_time.clear()
                    self._pressed_keys.clear()
                    self._first_keydown_time = None
                    self._first_keyup_time = None
                    self._second_keydown_time = None

                    if self._tail_timer:
                        try:
                            self._tail_timer.cancel()
                        except Exception:
                            pass
                        self._tail_timer = None

                    logger.info(f"✓ PyObjC Listener 重启成功 (尝试 {attempt}/{max_retries})")
                    return True

                except Exception as e:
                    logger.error(f"❌ PyObjC Listener 重启失败 (尝试 {attempt}/{max_retries}): {e}")
                    if attempt < max_retries:
                        logger.info(f"{retry_delay} 秒后重试...")
                        time.sleep(retry_delay)
                    else:
                        return False

            return False

        finally:
            # 确保重启锁被释放
            self._is_restarting = False
            self._restart_lock.release()

    def _reset_state(self) -> None:
        """
        重置状态到 IDLE (幂等操作)

        用于异常恢复、watchdog 触发等场景
        """
        old_state = self._state
        self._state = HotkeyState.IDLE
        self._last_activity_time = time.time()
        self._last_keydown_time.clear()

        # 清理双击+长按状态变量（仅翻译模式使用）
        self._first_keydown_time = None
        self._first_keyup_time = None
        self._second_keydown_time = None

        # 清理所有活跃的定时器（包括 _tail_timer）
        # 注意：这里会清理所有定时器，所以不需要单独处理 _tail_timer
        self._cleanup_all_timers()

        # 清空尾音定时器引用
        self._tail_timer = None

        if old_state != HotkeyState.IDLE:
            logger.warning(f"状态已重置: {old_state.value} → IDLE")

    def force_reset_state(self) -> None:
        """
        强制重置状态到 IDLE (用于错误恢复)

        当 AudioCapture 启动失败时，main.py 需要通知 HotkeyManager 恢复状态

        这是一个公共方法，供 main.py 在录音启动失败时调用
        """
        with self._state_lock:
            old_state = self._state
            if old_state == HotkeyState.IDLE:
                return  # 已经是 IDLE，无需重置

            logger.warning(f"强制重置状态: {old_state.value} → IDLE (录音启动失败)")

            # 取消所有活跃定时器
            self._cleanup_all_timers()

            # 重置状态
            self._state = HotkeyState.IDLE
            self._last_activity_time = time.time()

            # 清理按键状态
            self._pressed_keys.clear()
            self._first_keydown_time = None
            self._first_keyup_time = None
            self._second_keydown_time = None
            self._tail_timer = None

    def _schedule_timer(self, delay_seconds: float, callback, tag: str = None) -> threading.Timer:
        """
        创建并跟踪一个定时器（增强版 threading.Timer）

        Args:
            delay_seconds: 延迟时间（秒）
            callback: 回调函数
            tag: 可选的标签，用于调试

        Returns:
            创建的定时器对象
        """
        timer = threading.Timer(delay_seconds, callback)
        timer.daemon = True

        # 跟踪这个定时器
        with self._state_lock:
            self._active_timers.append(timer)

        logger.debug(f"创建定时器[{tag}]: {delay_seconds}s 后执行 (活跃定时器数: {len(self._active_timers)})")
        return timer

    def _cleanup_all_timers(self) -> None:
        """取消并清理所有活跃的定时器"""
        with self._state_lock:
            if not self._active_timers:
                return

            count = len(self._active_timers)
            for timer in self._active_timers:
                try:
                    timer.cancel()
                except Exception as e:
                    logger.debug(f"取消定时器时出错: {e}")

            self._active_timers.clear()
            logger.debug(f"清理了 {count} 个定时器")

    def _transition_state(self, new_state: HotkeyState) -> bool:
        """
        状态转换 (带验证) - v1.4.2: 支持动态触发模式

        Args:
            new_state: 目标状态

        Returns:
            是否转换成功
        """
        with self._state_lock:
            # 验证状态转换合法性（支持两种模式）
            valid_transitions = {
                # IDLE 状态可以转换到：
                HotkeyState.IDLE: [
                    HotkeyState.VOICE_RECORDING,          # 一次按键模式：语音输入开始录音
                    HotkeyState.TRANSLATE_RECORDING,      # v1.4.2: 一次按键模式：翻译开始录音
                    HotkeyState.WAIT_FIRST_RELEASE,       # 双击模式：第一次按键按下
                ],
                # 双击模式的状态转换
                HotkeyState.WAIT_FIRST_RELEASE: [
                    HotkeyState.WAIT_SECOND_KEY,          # 第一次快速释放
                    HotkeyState.IDLE,                     # 释放太慢，回到 IDLE
                ],
                HotkeyState.WAIT_SECOND_KEY: [
                    HotkeyState.WAIT_LONG_PRESS,          # 第二次按键按下
                    HotkeyState.IDLE,                     # 超时，回到 IDLE
                ],
                HotkeyState.WAIT_LONG_PRESS: [
                    HotkeyState.VOICE_RECORDING,          # v1.4.2: 语音输入双击模式长按确认
                    HotkeyState.TRANSLATE_RECORDING,      # 翻译双击模式长按确认
                    HotkeyState.IDLE,                     # 释放太早，回到 IDLE
                ],
                # 翻译录音状态
                HotkeyState.TRANSLATE_RECORDING: [
                    HotkeyState.TRANSLATE_TAIL_COLLECTING, # 按键释放，收集尾音
                    HotkeyState.IDLE,                     # 直接停止（兼容模式）
                ],
                HotkeyState.TRANSLATE_TAIL_COLLECTING: [
                    HotkeyState.IDLE,                     # 尾音收集完成
                ],
                # 语音输入录音状态（一次按键模式 + 尾音收集）
                HotkeyState.VOICE_RECORDING: [
                    HotkeyState.VOICE_TAIL_COLLECTING,    # 按键释放，收集尾音
                    HotkeyState.IDLE,                     # 直接停止（兼容模式）
                ],
                # 尾音收集状态
                HotkeyState.VOICE_TAIL_COLLECTING: [
                    HotkeyState.IDLE,                     # 尾音收集完成
                ],
            }

            if new_state not in valid_transitions.get(self._state, []):
                logger.warning(
                    f"非法状态转换: {self._state.value} → {new_state.value}，已忽略"
                )
                return False

            old_state = self._state
            self._state = new_state
            self._last_activity_time = time.time()

            logger.info(f"状态转换: {old_state.value} → {new_state.value}")
            return True

    def get_state(self) -> HotkeyState:
        """获取当前状态 - P0 重构"""
        return self._state

    def _on_press(self, key) -> None:
        """
        按键按下事件 - v1.4.2: 支持动态触发模式配置

        一次按键模式（single_press）:
        1. IDLE → 按下快捷键 → *_RECORDING（开始录音）
        2. *_RECORDING → 释放快捷键 → *_TAIL_COLLECTING（收集尾音）
        3. *_TAIL_COLLECTING → 延迟 200ms → IDLE（停止录音并提交）

        双击+长按模式（double_press）:
        1. IDLE → 第一次轻按（<150ms 释放）→ WAIT_SECOND_KEY
        2. WAIT_SECOND_KEY → 第二次按下（按住 >350ms）→ *_RECORDING
        3. *_RECORDING → 释放快捷键 → *_TAIL_COLLECTING（收集尾音）
        4. *_TAIL_COLLECTING → 延迟 200ms → IDLE（停止录音）
        """
        try:
            logger.info(f"🎯 [HotkeyManager._on_press] key={key}, 当前状态={self._state.value}")

            # 更新按键事件时间（用于检测 listener 静默失效）
            self._last_key_event_time = time.time()

            # 将按键转换为字符串表示
            key_str = self._key_to_string(key)

            # 添加到已按下集合
            self._pressed_keys.add(key_str)

            # 防抖检查（防止重复触发）
            current_time = time.time()
            last_time = self._last_keydown_time.get(key_str, 0)
            if current_time - last_time < (self.DEBOUNCE_MS / 1000):
                logger.debug(f"防抖: 忽略重复按下 ({key_str})")
                return

            self._last_keydown_time[key_str] = current_time

            # ========== 状态机处理 ==========
            with self._state_lock:
                # 根据配置动态判断是否匹配快捷键
                is_voice_hotkey = self._match_hotkey("voice_input", self._pressed_keys)
                is_translate_hotkey = self._match_hotkey("quick_translate", self._pressed_keys)

                # ========== 语音输入处理（根据模式动态选择） ==========
                if is_voice_hotkey and self._state == HotkeyState.IDLE:
                    if self._voice_mode == "single_press":
                        # ========== 一次按键模式 ==========
                        logger.info(f"[语音输入][一次按键] 开始录音 ({key_str})")
                        self._transition_state(HotkeyState.VOICE_RECORDING)
                        self._trigger_callback(HotkeyAction.VOICE_INPUT_PRESS)
                        return
                    else:  # double_press
                        # ========== 双击模式：第一次按键按下 ==========
                        logger.info(f"[语音输入][双击模式] 第一次按键按下 ({key_str})")
                        self._first_keydown_time = current_time
                        self._first_keyup_time = None
                        self._second_keydown_time = None
                        self._transition_state(HotkeyState.WAIT_FIRST_RELEASE)

                        # 启动超时定时器（如果 150ms 内没释放，取消）
                        def first_press_timeout():
                            with self._state_lock:
                                if self._state == HotkeyState.WAIT_FIRST_RELEASE:
                                    logger.info("[语音输入][双击模式] 第一次按键超时，回到 IDLE")
                                    self._reset_state()

                        timer = self._schedule_timer(
                            self.FIRST_RELEASE_TIMEOUT / 1000.0,
                            first_press_timeout,
                            tag="voice_first_press_timeout"
                        )
                        timer.start()
                        return

                # ========== 语音输入双击模式：第二次按键按下 ==========
                if is_voice_hotkey and self._voice_mode == "double_press" and self._state == HotkeyState.WAIT_SECOND_KEY:
                    logger.info(f"[语音输入][双击模式] 第二次按键按下 ({key_str})")

                    # 检查两次按键间隔
                    if self._first_keyup_time is None:
                        logger.warning("第一次按键未释放，忽略第二次按键")
                        return

                    interval = (current_time - self._first_keyup_time) * 1000  # 转换为毫秒
                    if interval > self.DOUBLE_CLICK_INTERVAL:
                        logger.info(f"两次按键间隔太长 ({interval:.0f}ms > {self.DOUBLE_CLICK_INTERVAL}ms)，回到 IDLE")
                        self._reset_state()
                        return

                    self._second_keydown_time = current_time
                    self._transition_state(HotkeyState.WAIT_LONG_PRESS)

                    # 启动长按检测定时器
                    def check_long_press():
                        with self._state_lock:
                            if self._state == HotkeyState.WAIT_LONG_PRESS:
                                logger.info(f"[语音输入][双击模式] 长按确认 ({self.LONG_PRESS_THRESHOLD}ms)，开始录音")
                                self._transition_state(HotkeyState.VOICE_RECORDING)
                                self._trigger_callback(HotkeyAction.VOICE_INPUT_PRESS)

                    timer = self._schedule_timer(
                        self.LONG_PRESS_THRESHOLD / 1000.0,
                        check_long_press,
                        tag="voice_long_press_check"
                    )
                    timer.start()
                    return

                # ========== 快速翻译处理（根据模式动态选择） ==========
                if is_translate_hotkey and self._state == HotkeyState.IDLE:
                    if self._translate_mode == "single_press":
                        # ========== 一次按键模式 ==========
                        logger.info(f"[快速翻译][一次按键] 开始录音 ({key_str})")
                        self._transition_state(HotkeyState.TRANSLATE_RECORDING)
                        self._trigger_callback(HotkeyAction.QUICK_TRANSLATE_PRESS)
                        return
                    else:  # double_press
                        # ========== 双击模式：第一次按键按下 ==========
                        logger.info(f"[快速翻译][双击模式] 第一次按键按下 ({key_str})")
                        self._first_keydown_time = current_time
                        self._first_keyup_time = None
                        self._second_keydown_time = None
                        self._transition_state(HotkeyState.WAIT_FIRST_RELEASE)

                        # 启动超时定时器（如果 150ms 内没释放，取消）
                        def first_press_timeout():
                            with self._state_lock:
                                if self._state == HotkeyState.WAIT_FIRST_RELEASE:
                                    logger.info("[快速翻译][双击模式] 第一次按键超时，回到 IDLE")
                                    self._reset_state()

                        timer = self._schedule_timer(
                            self.FIRST_RELEASE_TIMEOUT / 1000.0,
                            first_press_timeout,
                            tag="translate_first_press_timeout"
                        )
                        timer.start()
                        return

                # ========== 快速翻译双击模式：第二次按键按下 ==========
                if is_translate_hotkey and self._translate_mode == "double_press" and self._state == HotkeyState.WAIT_SECOND_KEY:
                    logger.info(f"[快速翻译][双击模式] 第二次按键按下 ({key_str})")

                    # 检查两次按键间隔
                    if self._first_keyup_time is None:
                        logger.warning("第一次按键未释放，忽略第二次按键")
                        return

                    interval = (current_time - self._first_keyup_time) * 1000  # 转换为毫秒
                    if interval > self.DOUBLE_CLICK_INTERVAL:
                        logger.info(f"两次按键间隔太长 ({interval:.0f}ms > {self.DOUBLE_CLICK_INTERVAL}ms)，回到 IDLE")
                        self._reset_state()
                        return

                    self._second_keydown_time = current_time
                    self._transition_state(HotkeyState.WAIT_LONG_PRESS)

                    # 启动长按检测定时器
                    def check_long_press():
                        with self._state_lock:
                            if self._state == HotkeyState.WAIT_LONG_PRESS:
                                logger.info(f"[快速翻译][双击模式] 长按确认 ({self.LONG_PRESS_THRESHOLD}ms)，开始录音")
                                self._transition_state(HotkeyState.TRANSLATE_RECORDING)
                                self._trigger_callback(HotkeyAction.QUICK_TRANSLATE_PRESS)

                    timer = self._schedule_timer(
                        self.LONG_PRESS_THRESHOLD / 1000.0,
                        check_long_press,
                        tag="translate_long_press_check"
                    )
                    timer.start()
                    return

                if self._state == HotkeyState.WAIT_LONG_PRESS:
                    # ========== 在等待长按期间又按了键 ==========
                    logger.info("长按等待期间重复按键，忽略")
                    # 保持当前状态，等待长按定时器触发

        except Exception as e:
            logger.error(f"处理按键按下事件失败: {e}")

    def _on_release(self, key) -> None:
        """
        按键释放事件 - v1.4.2: 支持动态触发模式配置

        一次按键模式（single_press）:
        - *_RECORDING → 释放快捷键 → *_TAIL_COLLECTING（收集 200ms 尾音）
        - *_TAIL_COLLECTING → IDLE（停止录音）

        双击模式（double_press）:
        - WAIT_FIRST_RELEASE → 检测是否快速释放 (<150ms)
        - WAIT_LONG_PRESS → 释放太早，取消
        - *_RECORDING → 释放快捷键 → *_TAIL_COLLECTING（收集 200ms 尾音）
        - *_TAIL_COLLECTING → IDLE（停止录音）
        """
        try:
            # 更新按键事件时间（用于检测 listener 静默失效）
            self._last_key_event_time = time.time()

            # 将按键转换为字符串表示
            key_str = self._key_to_string(key)

            # 从已按下集合移除
            self._pressed_keys.discard(key_str)

            current_time = time.time()

            # ========== 状态机处理 ==========
            with self._state_lock:
                # 根据配置动态判断是否匹配快捷键
                voice_keys = self._hotkeys.get("voice_input", set())
                translate_keys = self._hotkeys.get("quick_translate", set())

                is_voice_key = voice_keys and key_str in voice_keys
                is_translate_key = translate_keys and key_str in translate_keys

                # ========== 双击模式：第一次按键释放（语音输入） ==========
                if is_voice_key and self._voice_mode == "double_press" and self._state == HotkeyState.WAIT_FIRST_RELEASE:
                    release_time = (current_time - self._first_keydown_time) * 1000  # 毫秒

                    if release_time <= self.FIRST_RELEASE_TIMEOUT:
                        # 快速释放，进入等待第二次按键状态
                        logger.info(f"[语音输入][双击模式] 第一次快速释放 ({release_time:.0f}ms < {self.FIRST_RELEASE_TIMEOUT}ms)")
                        self._first_keyup_time = current_time
                        self._transition_state(HotkeyState.WAIT_SECOND_KEY)

                        # 启动超时定时器（如果 500ms 内没第二次按键，取消）
                        def double_click_timeout():
                            with self._state_lock:
                                if self._state == HotkeyState.WAIT_SECOND_KEY:
                                    logger.info("[语音输入][双击模式] 双击超时（无第二次按键），回到 IDLE")
                                    self._reset_state()

                        timer = self._schedule_timer(
                            self.DOUBLE_CLICK_INTERVAL / 1000.0,
                            double_click_timeout,
                            tag="voice_double_click_timeout"
                        )
                        timer.start()
                    else:
                        # 释放太慢，取消
                        logger.info(f"[语音输入][双击模式] 第一次释放太慢 ({release_time:.0f}ms)，回到 IDLE")
                        self._reset_state()
                    return

                # ========== 双击模式：长按等待期间释放（语音输入） ==========
                if is_voice_key and self._voice_mode == "double_press" and self._state == HotkeyState.WAIT_LONG_PRESS:
                    logger.info("[语音输入][双击模式] 长按等待期间释放，回到 IDLE")
                    self._reset_state()
                    return

                # ========== 双击模式：第一次按键释放（快速翻译） ==========
                if is_translate_key and self._translate_mode == "double_press" and self._state == HotkeyState.WAIT_FIRST_RELEASE:
                    release_time = (current_time - self._first_keydown_time) * 1000  # 毫秒

                    if release_time <= self.FIRST_RELEASE_TIMEOUT:
                        # 快速释放，进入等待第二次按键状态
                        logger.info(f"[快速翻译][双击模式] 第一次快速释放 ({release_time:.0f}ms < {self.FIRST_RELEASE_TIMEOUT}ms)")
                        self._first_keyup_time = current_time
                        self._transition_state(HotkeyState.WAIT_SECOND_KEY)

                        # 启动超时定时器（如果 500ms 内没第二次按键，取消）
                        def double_click_timeout():
                            with self._state_lock:
                                if self._state == HotkeyState.WAIT_SECOND_KEY:
                                    logger.info("[快速翻译][双击模式] 双击超时（无第二次按键），回到 IDLE")
                                    self._reset_state()

                        timer = self._schedule_timer(
                            self.DOUBLE_CLICK_INTERVAL / 1000.0,
                            double_click_timeout,
                            tag="translate_double_click_timeout"
                        )
                        timer.start()
                    else:
                        # 释放太慢，取消
                        logger.info(f"[快速翻译][双击模式] 第一次释放太慢 ({release_time:.0f}ms)，回到 IDLE")
                        self._reset_state()
                    return

                # ========== 双击模式：长按等待期间释放（快速翻译） ==========
                if is_translate_key and self._translate_mode == "double_press" and self._state == HotkeyState.WAIT_LONG_PRESS:
                    logger.info("[快速翻译][双击模式] 长按等待期间释放，回到 IDLE")
                    self._reset_state()
                    return

                # ========== 语音输入录音结束 + 尾音收集（通用，两种模式都使用） ==========
                if is_voice_key and self._state == HotkeyState.VOICE_RECORDING:
                    logger.info("[语音输入] 录音结束，开始收集尾音...")

                    # 状态转换: VOICE_RECORDING → VOICE_TAIL_COLLECTING
                    self._transition_state(HotkeyState.VOICE_TAIL_COLLECTING)

                    # 启动尾音收集定时器（延迟 200ms 后真正停止）
                    def finish_voice_tail_collecting():
                        with self._state_lock:
                            if self._state == HotkeyState.VOICE_TAIL_COLLECTING:
                                logger.info(f"[语音输入] 尾音收集完成 ({self.TAIL_SOUND_DELAY}ms)")
                                # 状态转换: VOICE_TAIL_COLLECTING → IDLE
                                self._transition_state(HotkeyState.IDLE)
                                # 触发停止录音回调
                                self._trigger_callback(HotkeyAction.VOICE_INPUT_RELEASE)

                    # 取消之前的尾音定时器（如果有）
                    if self._tail_timer:
                        self._tail_timer.cancel()
                        # 从活跃定时器列表中移除
                        with self._state_lock:
                            if self._tail_timer in self._active_timers:
                                self._active_timers.remove(self._tail_timer)
                                logger.debug(f"从活跃定时器列表移除旧的尾音定时器")

                    # 启动新的尾音定时器
                    self._tail_timer = threading.Timer(
                        self.TAIL_SOUND_DELAY / 1000.0,
                        finish_voice_tail_collecting
                    )
                    self._tail_timer.daemon = True
                    # 添加到活跃定时器列表
                    with self._state_lock:
                        self._active_timers.append(self._tail_timer)
                    logger.debug(f"创建尾音定时器[voice]: {self.TAIL_SOUND_DELAY}ms (活跃定时器数: {len(self._active_timers)})")
                    self._tail_timer.start()
                    return

                # ========== 快速翻译录音结束 + 尾音收集（通用，两种模式都使用） ==========
                if is_translate_key and self._state == HotkeyState.TRANSLATE_RECORDING:
                    logger.info("[快速翻译] 录音结束，开始收集尾音...")

                    # 状态转换: TRANSLATE_RECORDING → TRANSLATE_TAIL_COLLECTING
                    self._transition_state(HotkeyState.TRANSLATE_TAIL_COLLECTING)

                    # 启动尾音收集定时器（延迟 200ms 后真正停止）
                    def finish_translate_tail_collecting():
                        with self._state_lock:
                            if self._state == HotkeyState.TRANSLATE_TAIL_COLLECTING:
                                logger.info(f"[快速翻译] 尾音收集完成 ({self.TAIL_SOUND_DELAY}ms)")
                                # 状态转换: TRANSLATE_TAIL_COLLECTING → IDLE
                                self._transition_state(HotkeyState.IDLE)
                                # 触发停止录音回调
                                self._trigger_callback(HotkeyAction.QUICK_TRANSLATE_RELEASE)

                    # 取消之前的尾音定时器（如果有）
                    if self._tail_timer:
                        self._tail_timer.cancel()
                        # 从活跃定时器列表中移除
                        with self._state_lock:
                            if self._tail_timer in self._active_timers:
                                self._active_timers.remove(self._tail_timer)
                                logger.debug(f"从活跃定时器列表移除旧的尾音定时器")

                    # 启动新的尾音定时器
                    self._tail_timer = threading.Timer(
                        self.TAIL_SOUND_DELAY / 1000.0,
                        finish_translate_tail_collecting
                    )
                    self._tail_timer.daemon = True
                    # 添加到活跃定时器列表
                    with self._state_lock:
                        self._active_timers.append(self._tail_timer)
                    logger.debug(f"创建尾音定时器[translate]: {self.TAIL_SOUND_DELAY}ms (活跃定时器数: {len(self._active_timers)})")
                    self._tail_timer.start()
                    return

        except Exception as e:
            logger.error(f"处理按键释放事件失败: {e}")

    def _key_to_string(self, key) -> str:
        """
        将按键转换为字符串表示

        v1.4.0: PyObjC 已直接返回字符串键名
        此方法现在直接返回字符串，保持接口兼容性
        """
        # PyObjC keyboard listener 已经返回字符串键名
        # 直接返回即可
        if isinstance(key, str):
            return key
        # 兼容其他可能的输入类型
        return str(key)

    def _trigger_callback(self, action: HotkeyAction) -> None:
        """触发回调函数"""
        callback = self._callbacks.get(action)
        if callback:
            try:
                callback()
            except Exception as e:
                logger.error(f"回调执行失败 ({action.value}): {e}")
        else:
            logger.warning(f"未注册回调: {action.value}")

    def check_hotkey_conflict(self, hotkey_str: str) -> Optional[str]:
        """
        检查快捷键是否与系统或其他应用冲突

        Args:
            hotkey_str: 快捷键字符串

        Returns:
            冲突描述，无冲突返回 None
        """
        # 常见系统快捷键列表
        system_hotkeys = {
            "darwin": [  # macOS
                "cmd+space", "cmd+tab", "cmd+q", "cmd+w", "cmd+c", "cmd+v",
                "cmd+option+esc", "cmd+shift+3", "cmd+shift+4", "cmd+shift+5",
                "ctrl+up", "ctrl+down", "ctrl+left", "ctrl+right",
            ],
            "windows": [  # Windows
                "ctrl+escape", "ctrl+shift+esc", "ctrl+alt+delete",
                "win+e", "win+d", "win+l", "win+r", "win+tab",
                "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+z", "ctrl+a",
                "alt+tab", "alt+f4", "print_screen",
            ],
        }

        platform = "darwin" if IS_MACOS else "windows"
        hotkey_normalized = hotkey_str.lower().replace(" ", "")

        if hotkey_normalized in system_hotkeys.get(platform, []):
            return f"与系统快捷键冲突: {hotkey_str}"

        return None

    def is_running(self) -> bool:
        """检查监听器是否正在运行"""
        if self._listener is None:
            return False
        try:
            return self._listener.is_alive()  # 是方法调用，不是属性
        except:
            return False

    def recover(self) -> bool:
        """
        一键恢复：检查并恢复 listener 和 watchdog

        这是一个幂等操作，可以多次调用

        Returns:
            是否恢复成功
        """
        logger.info("开始一键恢复快捷键系统...")
        success = True

        # 检查并恢复 watchdog
        if not self.is_watchdog_alive():
            logger.warning("Watchdog 未运行，尝试重启...")
            if not self.restart_watchdog():
                success = False

        # 检查并恢复 listener
        listener_status = self.get_listener_status()
        if not listener_status['thread_alive'] or listener_status['health'] == '可能已静默失效':
            logger.warning(f"Listener 状态异常 ({listener_status['health']})，尝试重启...")
            if not self.restart_listener():
                success = False

        if success:
            logger.info("✓ 快捷键系统恢复成功")
        else:
            logger.error("✗ 快捷键系统恢复失败")

        return success

    def restart_watchdog(self) -> bool:
        """
        重启 watchdog（幂等操作）

        可以多次调用，不会重复创建

        Returns:
            是否重启成功
        """
        try:
            # 先停止现有的 watchdog
            self._stop_watchdog()

            # 启动新的 watchdog
            self._start_watchdog()

            logger.info("✓ Watchdog 重启成功")
            return True

        except Exception as e:
            logger.error(f"✗ Watchdog 重启失败: {e}")
            return False

    def restart_listener(self) -> bool:
        """
        重启 listener（幂等操作，带重试）

        可以多次调用，会安全地停止旧 listener 并启动新 listener

        Returns:
            是否重启成功
        """
        # 复用现有的 _restart_listener 方法（已包含重试逻辑）
        return self._restart_listener()


# ==================== 使用示例 ====================

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    def on_voice_press():
        print("语音输入: 按下")

    def on_voice_release():
        print("语音输入: 释放")

    def on_translate():
        print("快速翻译")

    manager = HotkeyManager()
    manager.register_callback(HotkeyAction.VOICE_INPUT_PRESS, on_voice_press)
    manager.register_callback(HotkeyAction.VOICE_INPUT_RELEASE, on_voice_release)
    manager.register_callback(HotkeyAction.QUICK_TRANSLATE, on_translate)

    # macOS: fn 键 (实际用 alt 代替), Windows: right_ctrl
    voice_hotkey = "alt" if IS_MACOS else "right_ctrl"
    translate_hotkey = "ctrl+shift+t"

    if manager.start(voice_hotkey, translate_hotkey):
        print("快捷键监听已启动，按 Ctrl+C 退出")
        try:
            import time
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            manager.stop()
