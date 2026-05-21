# core/audio_capture.py
# 音频采集模块 (含 VAD)

import array
import logging
import queue
import threading
import time
import wave
import webrtcvad
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Tuple

import sounddevice as sd
import numpy as np
from scipy import signal

from config import AUDIO_DIR, get_user_audio_dir, is_frozen

logger = logging.getLogger(__name__)

# 打包环境使用用户目录（可写），开发环境使用项目目录
_RECORDING_DIR = get_user_audio_dir() if is_frozen() else AUDIO_DIR

# Pro v2.0.5: PortAudio 模块级健康状态。
# 之前 _close_thread / _is_warmed 都挂在实例上，main.py 每次按键 new AudioCapture() →
# Layer 1 的 close-join 形同虚设；reinit 失败也无处记录。改成模块级单点。
_PA_LOCK = threading.Lock()
_PA_UNHEALTHY: bool = False               # True = PortAudio 已知卡死，禁止再开 stream
_PA_UNHEALTHY_REASON: str = ""
_PA_LAST_CLOSE_THREAD: Optional[threading.Thread] = None  # 最近一次 close 线程，跨实例可见
_PA_REINIT_IN_PROGRESS: bool = False      # 防止并发 reinit


def _mark_portaudio_unhealthy(reason: str) -> None:
    """标记 PortAudio 已知卡死。下次 start_recording 立即 fail-fast。"""
    global _PA_UNHEALTHY, _PA_UNHEALTHY_REASON
    with _PA_LOCK:
        _PA_UNHEALTHY = True
        _PA_UNHEALTHY_REASON = reason
    logger.error(f"🚨 [PA-Health] PortAudio 标记为 unhealthy: {reason}")


def _mark_portaudio_healthy() -> None:
    """reinit 成功后清除 unhealthy 标记。"""
    global _PA_UNHEALTHY, _PA_UNHEALTHY_REASON
    with _PA_LOCK:
        _PA_UNHEALTHY = False
        _PA_UNHEALTHY_REASON = ""
    logger.info("✅ [PA-Health] PortAudio 标记为 healthy")


def _is_portaudio_unhealthy() -> tuple[bool, str]:
    with _PA_LOCK:
        return _PA_UNHEALTHY, _PA_UNHEALTHY_REASON


def _try_reinit_portaudio_with_timeout(timeout: float = 5.0) -> bool:
    """
    在独立线程里跑 sd._terminate() + sd._initialize()，主调用方等 timeout 秒。
    超时不会救活 reinit 线程（C 层锁卡住没招），但至少调用方不会跟着一起卡死。
    成功返回 True 并清 unhealthy；失败/超时返回 False 并保持 unhealthy。
    """
    global _PA_REINIT_IN_PROGRESS
    with _PA_LOCK:
        if _PA_REINIT_IN_PROGRESS:
            logger.warning("⚠️ [PA-Reinit] 已有 reinit 在进行中，跳过")
            return False
        _PA_REINIT_IN_PROGRESS = True

    done = threading.Event()
    result = {"ok": False, "err": None}

    def _do_reinit():
        try:
            sd._terminate()
            sd._initialize()
            result["ok"] = True
        except Exception as e:
            result["err"] = e
        finally:
            done.set()

    t = threading.Thread(target=_do_reinit, name="PortAudioReinit", daemon=True)
    t.start()
    finished = done.wait(timeout=timeout)

    with _PA_LOCK:
        _PA_REINIT_IN_PROGRESS = False

    if not finished:
        logger.error(f"❌ [PA-Reinit] sd._terminate/_initialize 超过 {timeout}s 未返回，PortAudio 已死锁")
        return False
    if result["err"] is not None:
        logger.error(f"❌ [PA-Reinit] 异常: {result['err']}")
        return False
    logger.info("✅ [PA-Reinit] PortAudio 重置成功")
    _mark_portaudio_healthy()
    return True


class AudioCapture:
    """
    音频采集类

    功能:
    - 麦克风音频采集
    - WebRTC VAD 语音活动检测
    - 音频数据保存
    - 支持多麦克风设备
    """

    # VAD 参数
    VAD_FRAME_DURATION_MS = 30  # 每帧时长 (毫秒)
    VAD_AGGRESSIVENESS = 2      # 激进程度 (0-3)
    MAX_RECORDING_DURATION = 29  # 最大录音时长（秒）- 防止按键释放丢失导致录音卡住
    MIN_RECORDING_DURATION = 0.2  # 最小录音时长（秒）- 防止按键太短导致没录到音频

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        vad_threshold: int = 500,
        device: Optional[str] = None,
        max_recording_duration: int = MAX_RECORDING_DURATION,
        on_auto_stop: Optional[Callable] = None,
    ):
        """
        初始化音频采集器

        Args:
            sample_rate: 采样率 (默认 16000Hz)
            channels: 声道数 (默认 1)
            vad_threshold: VAD 静音阈值 (毫秒)
            device: 麦克风设备名称
            max_recording_duration: 最大录音时长（秒），防止按键释放丢失
            on_auto_stop: 自动停止时的回调函数（参数为音频数据）
        """
        self.sample_rate = sample_rate
        self.channels = channels
        self.vad_threshold = vad_threshold
        self.max_recording_duration = max_recording_duration
        self._on_auto_stop = on_auto_stop

        # 音频帧大小
        self.frame_size = int(sample_rate * self.VAD_FRAME_DURATION_MS / 1000)

        # VAD 检测器
        self._vad = webrtcvad.Vad(self.VAD_AGGRESSIVENESS)

        # 音频设备
        self._device_info = self._get_device_info(device)
        self._device_index = self._device_info["index"] if self._device_info else None

        # 录音状态
        self._is_recording = False
        self._audio_queue = queue.Queue()
        self._record_thread: Optional[threading.Thread] = None
        self._stream: Optional[sd.InputStream] = None
        self._timeout_thread: Optional[threading.Thread] = None

        # 录音开始时间（用于超时检测）
        self._recording_start_time: Optional[float] = None

        # 音频数据缓冲
        self._audio_buffer = []
        self._silence_frames = 0
        self._voice_detected = False

        # 诊断统计
        self._callback_count = 0  # 回调被调用次数
        self._last_callback_time: Optional[float] = None  # 最后一次回调时间

        # v1.3.5: 预热标志
        self._is_warmed = False

        # v1.5.1: 音频流创建同步（后台线程模式）
        self._stream_created_event = None    # threading.Event - 通知主线程创建完成
        self._stream_creation_result = None  # dict - 创建结果
        # v1.5.7: 超时从 2.0 → 3.0 秒。实测 PortAudio 偶尔阻塞 2005ms 刚好踩线，
        # 给一点 buffer 减少假阳性超时；真正卡死的设备问题 3s 内也能暴露。
        self._stream_creation_timeout = 3.0
        self._stream_lock = threading.RLock()  # 线程安全的 stream 访问锁

        # v1.5.2: 方案2+方案3 - 硬隔离 + 强制重启
        self._callback_disabled = False  # 禁用回调标志（用于停止录音后）
        self._close_thread = None  # 后台关闭音频流的线程

        # Layer 3 (bugfix-mic-stuck-2026-05-19): 全0数据 abort 信号
        self._abort_signal = threading.Event()  # 主线程 poll，由 callback set
        self._abort_reason: str = ""
        self._zero_data_start_ts: Optional[float] = None
        self._on_abort_callback: Optional[Callable[[str], None]] = None  # 主程序注册
        # Pro v2.0.1: callback 内维护"是否收到过非零音频"flag
        # （_voice_detected 由 is_voice() 设置但全项目无人调用，不能依赖）
        self._received_nonzero_audio: bool = False

        # v1.5.7: 主线程超时后通知后台线程"我已放弃，你成功也要把流关掉"，
        # 避免后台线程晚到的成功流变成孤儿（麦克风一直亮着）。
        self._creation_abandoned = False

        # v1.5.3: 音频预处理配置（提升 ASR 准确度）
        try:
            from config.settings import get_settings
            preprocess_cfg = get_settings().get("audio.preprocess", {}) or {}
        except Exception:
            preprocess_cfg = {}
        self._preprocess_enabled = bool(preprocess_cfg.get("enabled", True))
        self._dc_offset_removal = bool(preprocess_cfg.get("dc_offset_removal", True))
        self._high_pass_80hz = bool(preprocess_cfg.get("high_pass_80hz", True))
        self._auto_gain = bool(preprocess_cfg.get("auto_gain", True))
        self._target_rms = float(preprocess_cfg.get("target_rms", 3000))
        self._max_gain = float(preprocess_cfg.get("max_gain", 4.0))
        # 80Hz 一阶高通滤波系数 (在 16kHz 采样率): alpha = RC/(RC+dt), fc=80Hz
        # alpha = 1 / (1 + 2*pi*80/16000) ≈ 0.969
        self._hpf_alpha = 0.969
        if self._preprocess_enabled:
            logger.info(
                "音频预处理: DC=%s HPF80=%s AGC=%s target_rms=%.0f max_gain=%.1f",
                self._dc_offset_removal, self._high_pass_80hz,
                self._auto_gain, self._target_rms, self._max_gain,
            )

        # 确保音频目录存在
        _RECORDING_DIR.mkdir(parents=True, exist_ok=True)

        logger.info(f"音频采集器初始化完成 (设备: {self._device_info['name'] if self._device_info else '默认'})")

    def _get_device_info(self, device_name: Optional[str]) -> Optional[dict]:
        """
        获取音频设备信息

        Args:
            device_name: 设备名称 (None 则使用默认设备)

        Returns:
            设备信息字典
        """
        try:
            devices = sd.query_devices()

            # 查找指定设备
            if device_name:
                for i, dev in enumerate(devices):
                    if dev["name"] == device_name and dev["max_input_channels"] > 0:
                        return {
                            "index": i,
                            "name": dev["name"],
                            "channels": dev["max_input_channels"],
                        }
                logger.warning(f"未找到设备: {device_name}，使用默认设备")

            # 使用默认输入设备
            default_device = sd.query_devices(kind="input")
            return {
                "index": None,  # None 表示使用默认设备
                "name": default_device["name"],
                "channels": default_device["max_input_channels"],
            }

        except Exception as e:
            logger.error(f"获取音频设备失败: {e}")
            return None

    @staticmethod
    def list_devices() -> list:
        """列出所有可用的音频输入设备"""
        try:
            devices = sd.query_devices()
            input_devices = []

            for i, dev in enumerate(devices):
                if dev["max_input_channels"] > 0:
                    input_devices.append({
                        "index": i,
                        "name": dev["name"],
                        "channels": dev["max_input_channels"],
                        "sample_rate": int(dev["default_samplerate"]),
                    })

            return input_devices

        except Exception as e:
            logger.error(f"获取设备列表失败: {e}")
            return []

    def warmup(self) -> bool:
        """
        预热音频流

        v1.3.5 新增：通过创建并立即关闭测试流，触发 sounddevice 初始化
        这样后续 start_recording() 就能快速启动

        Returns:
            是否预热成功
        """
        if self._is_warmed:
            logger.debug("音频流已预热，跳过")
            return True

        logger.info("开始预热音频流...")
        warmup_start = time.perf_counter()

        try:
            # 创建测试流
            test_stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                device=self._device_index,
                dtype=np.int16,
                callback=lambda indata, frames, time, status: None,  # 空回调
            )

            # 启动流（触发 sounddevice 初始化）
            test_stream.start()

            # 等待流稳定（100ms 足够）
            time.sleep(0.1)

            # 立即停止并关闭
            test_stream.stop()
            test_stream.close()

            warmup_time = (time.perf_counter() - warmup_start) * 1000
            self._is_warmed = True

            logger.info(f"✓ 音频流预热完成 (耗时: {warmup_time:.2f}ms)")
            return True

        except Exception as e:
            logger.error(f"音频流预热失败: {e}")
            return False

    def check_microphone_available(self) -> tuple[bool, str]:
        """
        检查麦克风是否可用

        通过尝试创建测试流来检测麦克风是否可用，
        在正式录音前调用可以快速发现设备问题，避免阻塞在超时等待中。

        Returns:
            (is_available, error_message)
            - is_available: True 表示麦克风可用
            - error_message: 不可用时的错误描述（可用时为空字符串）
        """
        try:
            # 检查设备索引是否有效
            if self._device_index is not None:
                try:
                    device = sd.query_devices(self._device_index)
                    if device.get('max_input_channels', 0) == 0:
                        return False, f"设备 {device['name']} 不支持输入"
                except Exception as e:
                    return False, f"无法查询设备信息: {e}"

            # 尝试创建测试流（快速验证）
            # 这是最可靠的检测方式，能在阻塞前发现问题
            test_stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                device=self._device_index,
                dtype=np.int16,
            )
            test_stream.close()
            return True, ""

        except sd.PortAudioError as e:
            error_str = str(e).lower()
            if 'unavailable' in error_str or 'busy' in error_str:
                return False, "麦克风被其他应用占用"
            elif 'permission' in error_str or 'denied' in error_str or 'authorization' in error_str:
                return False, "未授权麦克风访问权限"
            else:
                return False, f"设备错误: {e}"
        except Exception as e:
            return False, f"未知错误: {e}"

    def start_recording(self) -> bool:
        """
        开始录音（使用后台线程创建音频流）

        v1.5.1 改进：在后台线程中创建音频流，避免阻塞主线程
        主线程等待最多 2 秒，超时则认为创建失败

        v1.5.2 改进：方案3兜底机制 - 检测并强制清理未关闭的旧流
        v1.6.0 改进：添加麦克风可用性预检测，快速发现设备问题

        Returns:
            是否启动成功
        """
        if self._is_recording:
            logger.warning("录音已在进行中")
            return True

        # Pro v2.0.5: PortAudio 已知卡死直接 fail-fast，不再耗 3s 等创建超时
        # 之前 main.py 每次按键 new AudioCapture()，旧实例的 close_thread 上次卡死
        # 但新实例感知不到，只能踩同样的 3s 创建超时。改成模块级健康检查。
        unhealthy, reason = _is_portaudio_unhealthy()
        if unhealthy:
            logger.error(f"❌ [PA-Health] PortAudio unhealthy ({reason})，跳过本次录音")
            try:
                from core import notifier
                notifier.notify("FastVoice Pro", "⚠️ 麦克风需要重启应用才能恢复")
            except Exception:
                pass
            self._is_recording = False
            self._recording_start_time = None
            return False

        # Layer 1 (bugfix-mic-stuck-2026-05-19): 等上次 close 线程结束（最多 2 秒）
        # 避免新流创建时旧 close 仍在 PortAudio C 层阻塞。
        # Pro v2.0.5: 用模块级 _PA_LAST_CLOSE_THREAD 替代实例属性，跨实例可见
        prev_close = _PA_LAST_CLOSE_THREAD
        if prev_close is not None and prev_close.is_alive():
            logger.debug("⏳ [Layer 1] 等待上次 close 线程结束（跨实例）...")
            prev_close.join(timeout=2.0)
            if prev_close.is_alive():
                logger.warning("⚠️ [Layer 1] 上次 close 2s 未结束，标记 unhealthy")
                _mark_portaudio_unhealthy("close_thread_hang")
                try:
                    from core import notifier
                    notifier.notify("FastVoice Pro", "⚠️ 麦克风异常，建议重启应用")
                except Exception:
                    pass
                self._is_recording = False
                self._recording_start_time = None
                return False
            else:
                logger.debug("✅ [Layer 1] 上次 close 已结束")

        # v1.5.8: 方案3 - 旧流清理改后台执行，避免主线程同步阻塞。
        # 之前是直接在锁内同步 stop()/close()，PortAudio 阻塞会拖死整个录音入口。
        # 现在：先把 self._stream 引用搬到本地、立即置 None，禁用回调，
        # 然后用 _close_stream_in_background 模式让另一个线程处理关闭，
        # 主线程立刻继续创建新流。
        if self._stream is not None:
            logger.warning("⚠️ [方案3] 检测到旧的音频流未关闭，后台清理")
            self._callback_disabled = True
            stale_stream = None
            with self._stream_lock:
                stale_stream = self._stream
                self._stream = None  # 立刻让 self._stream 为 None，新流可放心写入

            if stale_stream is not None:
                def close_stale_in_background(stream_to_close=stale_stream):
                    thread_id = threading.get_ident()
                    close_start = time.perf_counter()
                    try:
                        logger.debug(f"🔄 [方案3-后台-{thread_id}] 关闭遗留音频流...")
                        try:
                            stream_to_close.stop()
                        except Exception as e:
                            logger.warning(f"⚠️ [方案3-后台-{thread_id}] stop() 失败: {e}")
                        try:
                            stream_to_close.close()
                        except Exception as e:
                            logger.warning(f"⚠️ [方案3-后台-{thread_id}] close() 失败: {e}")
                        close_time = (time.perf_counter() - close_start) * 1000
                        logger.info(f"✅ [方案3-后台-{thread_id}] 遗留流已关闭 (耗时: {close_time:.2f}ms)")
                    except Exception as e:
                        logger.error(f"❌ [方案3-后台-{thread_id}] 关闭遗留流失败: {e}")

                threading.Thread(
                    target=close_stale_in_background,
                    name="StaleStreamCloser",
                    daemon=True,
                ).start()

        # 重置同步对象
        self._stream_created_event = threading.Event()
        self._stream_creation_result = {
            'success': False,
            'stream': None,
            'error': None
        }
        # v1.5.7: 每次启动都重置"已放弃"标志
        self._creation_abandoned = False

        try:
            # 重置缓冲和统计
            self._audio_buffer = []
            self._silence_frames = 0
            self._voice_detected = False
            self._callback_count = 0
            self._last_callback_time = None
            self._recording_start_time = time.time()
            self._is_recording = True
            self._callback_disabled = False  # v1.5.2: 重置回调禁用标志
            # Layer 3: 重置 abort 信号
            self._abort_signal.clear()
            self._abort_reason = ""
            self._zero_data_start_ts = None
            self._received_nonzero_audio = False  # Pro v2.0.1

            # 启动超时保护线程
            self._start_timeout_monitor()

            # 记录开始时间
            creation_start = time.perf_counter()

            logger.info(f"🎙️ [音频流] 开始创建 (设备: {self._device_info['name']}, "
                       f"采样率: {self.sample_rate}Hz)")

            # 在后台线程中创建音频流
            def create_stream_in_background():
                """后台线程：创建并启动音频流"""
                thread_id = threading.get_ident()
                logger.debug(f"🔄 [后台线程-{thread_id}] 开始创建音频流...")

                stream = None
                try:
                    stream = sd.InputStream(
                        samplerate=self.sample_rate,
                        channels=self.channels,
                        device=self._device_index,
                        dtype=np.int16,
                        callback=self._audio_callback,
                    )
                    logger.debug(f"🔄 [后台线程-{thread_id}] InputStream 创建成功")

                    stream.start()
                    logger.debug(f"🔄 [后台线程-{thread_id}] stream.start() 成功")

                    # v1.5.7: 主线程可能已经超时放弃（_creation_abandoned=True）。
                    # 此时如果不在这里就地关闭 stream，它就会变成孤儿——麦克风
                    # 永远亮着，下一次 start_recording 也找不到它。
                    if self._creation_abandoned:
                        logger.warning(
                            f"⚠️ [后台线程-{thread_id}] 主线程已放弃等待，"
                            f"就地关闭迟到的音频流以释放麦克风"
                        )
                        try:
                            stream.stop()
                            stream.close()
                        except Exception as close_err:
                            logger.error(
                                f"❌ [后台线程-{thread_id}] 关闭迟到流失败: {close_err}"
                            )
                        self._stream_creation_result['success'] = False
                        self._stream_creation_result['error'] = TimeoutError(
                            "stream creation completed after main thread timeout"
                        )
                    else:
                        # 记录成功结果
                        self._stream_creation_result['success'] = True
                        self._stream_creation_result['stream'] = stream

                except Exception as e:
                    logger.error(f"❌ [后台线程-{thread_id}] 创建失败: {e}")
                    self._stream_creation_result['success'] = False
                    self._stream_creation_result['error'] = e
                    # v1.5.7: 防御性兜底——如果 stream 已经创建但 start() 抛异常，
                    # 也要把它关掉，免得 PortAudio 内部资源泄漏。
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass

                finally:
                    # 通知主线程
                    self._stream_created_event.set()
                    logger.debug(f"🔄 [后台线程-{thread_id}] 完成创建流程")

            # 启动后台线程
            creation_thread = threading.Thread(
                target=create_stream_in_background,
                name="AudioStreamCreator",
                daemon=True  # 进程退出时自动清理
            )
            creation_thread.start()
            logger.debug(f"📌 [主线程] 后台线程已启动 (thread_id: {creation_thread.ident})")

            # 等待创建完成（带超时）
            logger.debug(f"⏳ [主线程] 等待音频流创建（最多 {self._stream_creation_timeout} 秒）...")

            if self._stream_created_event.wait(timeout=self._stream_creation_timeout):
                # 在超时时间内收到通知
                creation_time = (time.perf_counter() - creation_start) * 1000

                if self._stream_creation_result['success']:
                    # 创建成功
                    with self._stream_lock:
                        self._stream = self._stream_creation_result['stream']

                    logger.info(f"✅ [音频流] 创建成功 (耗时: {creation_time:.2f}ms)")
                    return True
                else:
                    # 创建失败
                    error = self._stream_creation_result['error']
                    logger.error(f"❌ [音频流] 创建失败: {error}")

                    # 友好的错误提示
                    self._log_device_error_hint(error)

                    # 清理状态
                    self._is_recording = False
                    self._recording_start_time = None
                    return False
            else:
                # 超时
                creation_time = (time.perf_counter() - creation_start) * 1000
                logger.error(f"⏱️ [音频流] 创建超时 ({creation_time:.2f}ms)，"
                            f"超过 {self._stream_creation_timeout} 秒")

                # v1.5.7: 通知后台线程"我已放弃，你晚到的成功流也要关掉"。
                # 这必须在检查 result 之前设置：如果后台线程现在还在 stream.start()
                # 中阻塞，等它出来时会读到这个标志并就地关流。
                self._creation_abandoned = True

                # 诊断信息
                logger.warning("💡 [诊断] PortAudio 可能阻塞在 C 层面")
                logger.warning("💡 [诊断] 可能原因：")
                logger.warning("   - 麦克风被其他应用占用")
                logger.warning("   - macOS 隐私设置未授权")
                logger.warning("   - 音频驱动问题")

                # Pro v2.0.5: 创建超时即标记 unhealthy，避免下次按键再耗 3s
                # 同时尝试一次带超时的 reinit（5s），救得活就清 unhealthy
                _mark_portaudio_unhealthy("stream_create_timeout")
                if _try_reinit_portaudio_with_timeout(timeout=5.0):
                    logger.info("🔄 [PA-Health] reinit 成功，下次按键可重试")
                    try:
                        from core import notifier
                        notifier.notify("FastVoice Pro", "麦克风已恢复，请重新录音")
                    except Exception:
                        pass
                else:
                    logger.error("❌ [PA-Health] reinit 失败/超时，需要重启应用")
                    try:
                        from core import notifier
                        notifier.notify("FastVoice Pro", "⚠️ 麦克风死锁，请重启应用")
                    except Exception:
                        pass

                # v1.5.7: 处理 race condition - 后台线程可能在 wait() 返回 False
                # 之后刚好把 stream 写到 result 里。短等 0.5s 让它跑完 finally
                # （此时 _creation_abandoned 已 True，它要么在 finally 前就地关了，
                # 要么把 stream 留在了 result 里供我们关）。
                creation_thread.join(timeout=0.5)

                late_stream = self._stream_creation_result.get('stream')
                if late_stream is not None:
                    logger.warning("⚠️ [音频流] 检测到超时后到达的成功流，立即关闭释放麦克风")
                    try:
                        late_stream.stop()
                        late_stream.close()
                    except Exception as close_err:
                        logger.error(f"❌ 关闭迟到流失败: {close_err}")
                    self._stream_creation_result['stream'] = None
                    self._stream_creation_result['success'] = False

                # 清理状态
                self._is_recording = False
                self._recording_start_time = None
                return False

        except Exception as e:
            logger.error(f"❌ [start_recording] 异常: {e}")
            self._is_recording = False
            self._recording_start_time = None
            return False

    def _log_device_error_hint(self, error: Exception) -> None:
        """
        根据错误类型给出友好提示

        Args:
            error: 异常对象
        """
        error_str = str(error).lower()

        if 'unavailable' in error_str or 'busy' in error_str:
            logger.warning("💡 [提示] 麦克风可能被其他应用占用，请关闭其他使用麦克风的应用")
        elif 'permission' in error_str or 'denied' in error_str or 'authorization' in error_str:
            logger.warning("💡 [提示] 请在 系统设置 > 隐私与安全性 > 麦克风 中允许此应用访问")
        elif 'device' in error_str or 'not found' in error_str:
            logger.warning("💡 [提示] 未找到指定的麦克风设备，请在设置中选择其他设备")

    def stop_recording(self) -> Optional[bytes]:
        """
        停止录音并返回音频数据

        v1.5.2 改进：方案2 - 硬隔离
        - 先复制音频数据
        - 立即标记状态并禁用回调
        - 后台关闭音频流（不阻塞返回）
        - 立即返回 wav_data

        Returns:
            WAV 格式音频数据 (bytes)
        """
        if not self._is_recording:
            return None

        try:
            # 检查录音时长，如果太短则等待
            if self._recording_start_time:
                elapsed = time.time() - self._recording_start_time
                if elapsed < self.MIN_RECORDING_DURATION:
                    # 等待直到达到最小录音时长
                    wait_time = self.MIN_RECORDING_DURATION - elapsed
                    logger.debug(f"录音时长 {elapsed:.3f}s 太短，等待 {wait_time:.3f}s")
                    time.sleep(wait_time)

            # Pro v2.0.4: tail-grace v2 — 等 buffer 累积时长追上按键时长
            # v2.0.3 用"callback 静默 ≥60ms"判断 drain，但 stream.stop() 还没调用前
            # callback 持续触发，条件永远不满足 → 每次跑满 300ms。
            # 改为直接比较 buffer 时长 vs 按键时长：target 是 elapsed，buf 追上即停。
            # 失败场景（callback 从未触发）立即跳过，不拖延。
            if self._recording_start_time and self._callback_count > 0:
                target_seconds = time.time() - self._recording_start_time
                tail_deadline = time.time() + 0.30
                tail_wait_start = time.time()
                bytes_per_sec = self.sample_rate * 2  # int16 单声道
                while time.time() < tail_deadline:
                    buf_bytes = sum(len(b) for b in self._audio_buffer)
                    buf_seconds = buf_bytes / bytes_per_sec
                    # 50ms tolerance：buffer 追上按键时长 - 50ms 即认为 drain 充分
                    if buf_seconds >= target_seconds - 0.05:
                        break
                    time.sleep(0.01)
                final_buf_sec = sum(len(b) for b in self._audio_buffer) / bytes_per_sec
                waited_ms = (time.time() - tail_wait_start) * 1000
                logger.debug(
                    f"[tail-grace] 等 {waited_ms:.0f}ms "
                    f"(target={target_seconds:.2f}s, buf={final_buf_sec:.2f}s)"
                )

            # v1.5.2: 方案2 - 先复制音频数据（防止后续操作失败）
            audio_buffer = self._audio_buffer.copy() if self._audio_buffer else []

            # 计算实际录音时长
            recording_duration = 0.0
            if self._recording_start_time:
                recording_duration = time.time() - self._recording_start_time

            # v1.5.2: 方案2 - 立即标记状态
            self._is_recording = False
            self._recording_start_time = None
            self._callback_disabled = True  # 禁用回调（防止竞态）

            # 停止超时监控线程
            self._timeout_thread = None

            # 输出诊断信息
            logger.info(f"停止录音，时长: {recording_duration:.3f}s")
            logger.info(f"  回调调用次数: {self._callback_count}")
            logger.info(f"  缓冲区帧数: {len(audio_buffer)}")
            if self._last_callback_time:
                time_since_last = time.time() - self._last_callback_time
                logger.info(f"  最后回调: {time_since_last:.3f}s 前")

            # 检查是否有音频数据
            if not audio_buffer:
                logger.warning(f"❌ 没有录制到音频数据 (录音时长: {recording_duration:.3f}s)")
                logger.warning(f"诊断信息:")
                logger.warning(f"  回调调用次数: {self._callback_count}")

                if self._callback_count == 0:
                    logger.warning(f"  问题: 音频回调从未被调用！")
                    logger.warning(f"  可能原因:")
                    logger.warning(f"    1. 音频流创建失败但未报错")
                    logger.warning(f"    2. 麦克风设备被其他应用占用")
                    logger.warning(f"    3. 麦克风驱动程序问题")
                    logger.warning(f"  建议: 尝试重启应用或更换麦克风设备")
                else:
                    logger.warning(f"  问题: 回调被调用了 {self._callback_count} 次，但缓冲区为空！")
                    logger.warning(f"  可能原因:")
                    logger.warning(f"    1. 回调函数抛出异常")
                    logger.warning(f"    2. 内存不足")
                    logger.warning(f"    3. 音频流内部错误")

                # v1.5.2: 方案2 - 后台关闭流（即使没有音频数据也要关闭）
                self._close_stream_in_background()

                return None

            # 转换为 WAV 格式
            logger.debug("开始转换音频为 WAV 格式")
            wav_data = self._convert_to_wav(audio_buffer)

            # 计算音频时长（Pro v2.0.4 修正：之前误用 VAD_FRAME_DURATION_MS，
            # 但 buffer 里 chunk 不是 30ms VAD 帧，导致日志显示音频时长虚高 ~30 倍）
            total_audio_bytes = sum(len(b) for b in audio_buffer)
            audio_duration = total_audio_bytes / (self.sample_rate * 2)  # int16
            logger.info(
                f"录音完成: 时长 {recording_duration:.2f}s, 音频 {audio_duration:.2f}s, "
                f"{len(audio_buffer)} chunks, {total_audio_bytes} bytes"
            )

            # v1.5.2: 方案2 - 后台关闭音频流（不阻塞返回）
            self._close_stream_in_background()

            # 立即返回 wav_data
            return wav_data

        except Exception as e:
            logger.error(f"停止录音失败: {e}")
            # 确保状态被重置
            self._is_recording = False
            self._callback_disabled = True
            # v1.5.1: 使用锁保护 stream 访问
            with self._stream_lock:
                self._stream = None
            return None

    def _close_stream_in_background(self) -> None:
        """
        v1.5.2: 方案2 - 在后台关闭音频流（不阻塞主流程）

        这个方法会在后台线程中执行以下操作：
        1. 调用 stream.stop()
        2. 调用 stream.close()
        3. 设置 self._stream = None

        即使这些操作阻塞或失败，也不影响主流程的执行。
        """
        # Layer 1 (bugfix-mic-stuck-2026-05-19): 立即置 None，下次 start 不再误判 stale
        stream_to_close = None
        with self._stream_lock:
            stream_to_close = self._stream
            self._stream = None

        if stream_to_close is None:
            return

        # Layer 2 (bugfix-mic-stuck-2026-05-19): 3s watchdog，超时尝试 PortAudio reinit
        # Pro v2.0.5: 用 _try_reinit_portaudio_with_timeout 替代直接 sd._terminate()
        # 之前的实现 watchdog Timer 直接调 sd._terminate()，但 _terminate 自身也走
        # PortAudio C 层互斥锁，跟卡住的 close 抢锁，结果 watchdog 自己卡死，连
        # "❌ reinit 失败"日志都打不出来。改成 reinit 跑独立线程，主调用方等 5s。
        close_done = threading.Event()

        def force_reinit_portaudio():
            if close_done.is_set():
                return
            logger.error("🚨 [Layer 2 watchdog] close 超过 3s，触发带超时的 PortAudio reinit")
            _mark_portaudio_unhealthy("close_hang_3s")
            ok = _try_reinit_portaudio_with_timeout(timeout=5.0)
            try:
                from core import notifier
                if ok:
                    notifier.notify("FastVoice Pro", "麦克风已自动恢复，可以重新录音")
                else:
                    notifier.notify("FastVoice Pro", "⚠️ 麦克风死锁，请重启应用")
            except Exception:
                pass

        watchdog = threading.Timer(3.0, force_reinit_portaudio)
        watchdog.daemon = True
        watchdog.start()

        def close_in_background():
            """后台线程：关闭音频流"""
            thread_id = threading.get_ident()
            close_start = time.perf_counter()

            try:
                logger.debug(f"🔄 [关闭线程-{thread_id}] 开始关闭音频流...")

                if stream_to_close:
                    stream_to_close.stop()
                    logger.debug(f"🔄 [关闭线程-{thread_id}] stream.stop() 完成")
                    stream_to_close.close()
                    logger.debug(f"🔄 [关闭线程-{thread_id}] stream.close() 完成")

                close_time = (time.perf_counter() - close_start) * 1000
                logger.info(f"✅ [关闭线程-{thread_id}] 音频流已关闭 (耗时: {close_time:.2f}ms)")

            except Exception as e:
                logger.error(f"❌ [关闭线程-{thread_id}] 关闭音频流失败: {e}")
            finally:
                # Layer 2: 标记 close 已完成，watchdog 不再触发
                close_done.set()
                watchdog.cancel()
            # Layer 1: self._stream 已在 _close_stream_in_background 同步置 None
            # 这里不能再置 None，避免误清新流（next start_recording 后 self._stream 是新流）

        # 启动后台关闭线程
        self._close_thread = threading.Thread(
            target=close_in_background,
            name="AudioStreamCloser",
            daemon=True  # 进程退出时自动清理
        )
        self._close_thread.start()
        # Pro v2.0.5: 注册到模块级，让下次（即使是新实例的）start_recording 能感知
        global _PA_LAST_CLOSE_THREAD
        _PA_LAST_CLOSE_THREAD = self._close_thread
        logger.debug("📌 [主线程] 后台关闭线程已启动（已注册模块级）")

    def _audio_callback(self, indata, frames, time_info, status):
        """
        音频流回调函数
        
        v1.5.2 改进：添加 _callback_disabled 检查（方案2 - 硬隔离）
        v1.6.1 改进：添加日志限流和全0数据检测（防止日志刷屏导致的死机）
        """
        try:
            # v1.5.2: 方案2 - 检查是否被禁用
            if self._callback_disabled:
                return

            current_time = time.time()

            # 更新统计信息
            self._callback_count += 1
            self._last_callback_time = current_time

            # v1.6.1: 状态日志限流 (防止 Input Overflow 刷屏)
            if status:
                if not hasattr(self, '_last_status_log_time'):
                    self._last_status_log_time = 0
                
                if current_time - self._last_status_log_time > 2.0:
                    logger.warning(f"音频流状态: {status} (已限流日志)")
                    self._last_status_log_time = current_time

            # 转换为 bytes
            audio_bytes = indata.tobytes()
            
            # Layer 3 (bugfix-mic-stuck-2026-05-19) Pro v2.0.1
            # 仅"开头 3s 内全 0 且从未收到过任何非零样本"才 abort
            # 修复 Pro v2.0.0 误伤：v2.0.0 用户按住键中途 1s 静音也会被 abort
            # 真实失败场景（权限拒/硬件未连/麦克风没开）= 一开始就全0 且永远不出非零数据
            # 用户暂停 / 安静环境 = 已经收过非零样本，永久跳过 abort 检查
            if np.any(indata):
                self._received_nonzero_audio = True
                self._zero_data_start_ts = None
            elif not self._received_nonzero_audio:
                # 从未收到过任何非零数据 → 真失败的早期信号
                if self._zero_data_start_ts is None:
                    self._zero_data_start_ts = current_time
                elif (current_time - self._zero_data_start_ts) > 3.0 and not self._abort_signal.is_set():
                    logger.error(
                        "🚨 [Layer 3] 起始 3s 全0 且从未收到非零样本，主动 abort（reason=all_zero_no_audio_ever）"
                    )
                    self._abort_reason = "all_zero_no_audio_ever"
                    self._abort_signal.set()
                    if self._on_abort_callback:
                        try:
                            self._on_abort_callback(self._abort_reason)
                        except Exception as e:
                            logger.error(f"❌ [Layer 3] abort callback 异常: {e}")

            # 添加到队列（用于音量检测等）
            self._audio_queue.put(audio_bytes)

            # 直接添加到音频缓冲区
            self._audio_buffer.append(audio_bytes)

            # 每 100 次回调输出一次日志（约每 3 秒）；用 isEnabledFor 守卫
            # 避免 f-string + len() 在 INFO 级别下也被求值（音频回调是 50Hz 热路径）
            if self._callback_count % 100 == 0 and logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "音频回调已调用 %d 次，缓冲区大小: %d",
                    self._callback_count, len(self._audio_buffer)
                )

        except Exception as e:
            # v1.6.1: 异常日志限流
            if not hasattr(self, '_last_error_log_time'):
                self._last_error_log_time = 0
            
            current_time = time.time()
            if current_time - self._last_error_log_time > 1.0:
                logger.error(f"音频回调异常: {e} (已限流)")
                self._last_error_log_time = current_time

    def _preprocess_audio_buffer(self, audio_frames: list) -> list:
        """
        v1.5.3: 音频预处理（DC 偏置去除 + 80Hz 高通 + AGC）

        在送入 ASR 之前对原始 PCM 做轻量级清理，目标是提升语音识别准确度：
        1. DC 偏置去除：减去整段均值，消除廉价麦克风的直流分量
        2. 80Hz 一阶 IIR 高通：滚掉低频本底噪声（空调/电流声）
        3. AGC 自动增益：把整段 RMS 拉到 target_rms（上限 max_gain 防爆音）

        Args:
            audio_frames: 16-bit PCM 字节帧列表（每帧 = VAD_FRAME_DURATION_MS 毫秒）

        Returns:
            处理后的字节帧列表（结构与输入一致，仅修改样本值）
        """
        if not audio_frames:
            return audio_frames

        try:
            # 1) 拼接为整段 int16 数组
            raw = b"".join(audio_frames)
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            if samples.size == 0:
                return audio_frames

            # 2) DC 偏置去除
            if self._dc_offset_removal:
                samples = samples - float(np.mean(samples))

            # 3) 80Hz 一阶 IIR 高通（y[n] = α·(y[n-1] + x[n] - x[n-1])）
            #    向量化为 scipy.signal.lfilter，传递函数 b=[α,-α], a=[1,-α]，
            #    避免 Python for 循环（5s @ 16kHz 从 ~12.5ms 降到 ~0.55ms，提速 23×）
            if self._high_pass_80hz:
                alpha = self._hpf_alpha
                samples = signal.lfilter([alpha, -alpha], [1.0, -alpha], samples).astype(np.float32)

            # 4) AGC：把整段 RMS 拉到 target_rms，gain 上限 max_gain
            if self._auto_gain:
                rms = float(np.sqrt(np.mean(samples * samples)))
                if rms > 1.0:  # 避免静音段被无限放大
                    gain = self._target_rms / rms
                    gain = min(gain, self._max_gain)
                    if gain != 1.0:
                        samples = samples * gain

            # 5) 限幅 + 转回 int16
            np.clip(samples, -32768.0, 32767.0, out=samples)
            processed = samples.astype(np.int16)

            # 6) 切回与输入相同的帧结构
            frame_byte_size = self.frame_size * 2  # 16-bit = 2 bytes
            processed_bytes = processed.tobytes()
            new_frames = []
            for i in range(0, len(processed_bytes), frame_byte_size):
                new_frames.append(processed_bytes[i:i + frame_byte_size])
            return new_frames

        except Exception as e:
            logger.warning(f"音频预处理失败，回退到原始数据: {e}")
            return audio_frames

    def _convert_to_wav(self, audio_frames: list) -> bytes:
        """
        将音频帧转换为 WAV 格式

        v1.5.3: 在写 WAV 前先做音频预处理（提升 ASR 准确度）

        Args:
            audio_frames: 音频帧列表

        Returns:
            WAV 格式音频数据
        """
        import io

        # v1.5.3: 音频预处理（DC + HPF80 + AGC）
        if self._preprocess_enabled:
            audio_frames = self._preprocess_audio_buffer(audio_frames)

        # 创建内存缓冲区
        buffer = io.BytesIO()

        # 写入 WAV 文件
        with wave.open(buffer, "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(2)  # 16-bit = 2 bytes
            wf.setframerate(self.sample_rate)

            # 写入音频数据
            for frame in audio_frames:
                wf.writeframes(frame)

        return buffer.getvalue()

    def save_audio(self, audio_data: bytes, filename: Optional[str] = None) -> Path:
        """
        保存音频到文件

        Args:
            audio_data: WAV 格式音频数据
            filename: 文件名 (None 则自动生成)

        Returns:
            保存的文件路径
        """
        if filename is None:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"voice_{timestamp}.wav"

        filepath = _RECORDING_DIR / filename

        try:
            with open(filepath, "wb") as f:
                f.write(audio_data)

            logger.info(f"音频已保存: {filepath}")
            return filepath

        except Exception as e:
            logger.error(f"保存音频失败: {e}")
            raise

    def is_recording(self) -> bool:
        """是否正在录音"""
        return self._is_recording

    # Layer 3 (bugfix-mic-stuck-2026-05-19) 公开 API
    def is_aborted(self) -> bool:
        """录音是否被 Layer 3 主动 abort"""
        return self._abort_signal.is_set()

    def get_abort_reason(self) -> str:
        return self._abort_reason

    def set_abort_callback(self, callback: Optional[Callable[[str], None]]) -> None:
        """注册 abort 回调，让主程序立即响应（不必 poll is_aborted）"""
        self._on_abort_callback = callback

    def get_audio_level(self) -> float:
        """
        获取当前音频音量等级

        Returns:
            音量等级 (0.0 - 1.0)
        """
        if not self._is_recording or self._audio_queue.empty():
            return 0.0

        try:
            # 获取最新的音频帧
            audio_bytes = self._audio_queue.get_nowait()

            # 计算音量 (RMS)
            samples = np.frombuffer(audio_bytes, dtype=np.int16)
            rms = np.sqrt(np.mean(samples.astype(np.float32) ** 2))
            level = min(rms / 32768, 1.0)

            return level

        except queue.Empty:
            return 0.0

    def detect_voice_activity(self, audio_bytes: bytes) -> bool:
        """
        检测音频中是否包含语音

        Args:
            audio_bytes: 音频数据 (必须为 frame_size 大小)

        Returns:
            是否包含语音
        """
        try:
            # 确保数据长度正确
            if len(audio_bytes) != self.frame_size * 2:  # 16-bit = 2 bytes
                return False

            # VAD 检测
            is_speech = self._vad.is_speech(audio_bytes, self.sample_rate)

            if is_speech:
                self._voice_detected = True
                self._silence_frames = 0
            else:
                self._silence_frames += 1

            return is_speech

        except Exception as e:
            logger.error(f"VAD 检测失败: {e}")
            return False

    def should_stop_by_silence(self) -> bool:
        """
        检查是否应该因静音而停止录音

        Returns:
            是否应该停止
        """
        if not self._voice_detected:
            # 还没有检测到语音，不停止
            return False

        # 计算静音时长
        silence_duration = self._silence_frames * self.VAD_FRAME_DURATION_MS

        return silence_duration >= self.vad_threshold

    def _start_timeout_monitor(self) -> None:
        """启动录音超时监控线程"""
        def monitor():
            while self._is_recording and self._recording_start_time:
                elapsed = time.time() - self._recording_start_time
                if elapsed >= self.max_recording_duration:
                    logger.warning(f"录音超过最大时长 ({self.max_recording_duration}秒)，自动停止")

                    # v1.5.1: 使用锁检查音频流（线程安全）
                    stream_missing = False
                    with self._stream_lock:
                        if self._stream is None:
                            logger.error("音频流未创建，强制重置状态")
                            self._is_recording = False
                            self._recording_start_time = None
                            stream_missing = True

                    # v1.5.8: 即使没有音频流也要通知上层，让状态机回 IDLE。
                    # 否则 main.py 的 _state 会永远停在 *_RECORDING，下一次按键失败。
                    if stream_missing:
                        if self._on_auto_stop:
                            try:
                                self._on_auto_stop(b"")  # 空数据 = 触发上层走 IDLE 路径
                            except Exception as e:
                                logger.error(f"自动停止回调（无流）执行失败: {e}")
                        break

                    # 自动停止录音并获取音频数据
                    audio_data = self.stop_recording()
                    # v1.5.8: 即使 audio_data 为 None/空，也要通知上层 finalize，
                    # 防止状态机卡死。上层负责判断空数据并走 IDLE 路径。
                    if self._on_auto_stop:
                        try:
                            self._on_auto_stop(audio_data or b"")
                        except Exception as e:
                            logger.error(f"自动停止回调执行失败: {e}")
                    break
                time.sleep(0.5)  # 每秒检查两次

        self._timeout_thread = threading.Thread(target=monitor, daemon=True)
        self._timeout_thread.start()

    def get_recording_duration(self) -> float:
        """
        获取当前录音时长（秒）

        Returns:
            录音时长，未录音时返回 0
        """
        if not self._is_recording or not self._recording_start_time:
            return 0.0
        return time.time() - self._recording_start_time


# ==================== 使用示例 ====================

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s - %(levelname)s - %(message)s"
    )

    # 列出可用设备
    print("可用音频设备:")
    devices = AudioCapture.list_devices()
    for dev in devices:
        print(f"  [{dev['index']}] {dev['name']}")

    # 创建音频采集器
    capture = AudioCapture(
        sample_rate=16000,
        vad_threshold=500,
    )

    print("\n按回车开始录音，再按回车停止...")

    # 等待用户输入
    input()

    # 开始录音
    if capture.start_recording():
        print("录音中...")

        # 实时显示音量
        import time
        start_time = time.time()

        while capture.is_recording():
            level = capture.get_audio_level()
            elapsed = time.time() - start_time
            print(f"\r音量: [{level*100:6.2f}%] 时长: {elapsed:.1f}s", end="")

            # 检查是否应该停止（用户按回车）
            if capture._audio_queue.qsize() > 100:  # 模拟用户输入
                break

            time.sleep(0.1)

        # 停止录音
        audio_data = capture.stop_recording()

        if audio_data:
            # 保存音频
            filepath = capture.save_audio(audio_data)
            print(f"\n音频已保存到: {filepath}")
            print(f"文件大小: {len(audio_data)} bytes")
        else:
            print("\n没有录制到音频")
