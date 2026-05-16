# core/asr_engine.py
# 语音识别引擎 (基于 sherpa-onnx + SenseVoice)

import logging
import wave
from pathlib import Path
from typing import Optional

import numpy as np

from config import ASR_MODEL_DIR, is_frozen, get_settings
from models import get_model_manager, ModelType

logger = logging.getLogger(__name__)


# ==================== 异常定义 ====================

class ASRSilentError(Exception):
    """ASR 静音错误：音频信号太弱，无法识别"""
    pass


class ASREmptyResult(Exception):
    """ASR 空结果：模型未识别出文字（音频太短或无有效语音）"""
    pass


class ASREngine:
    """
    语音识别引擎

    使用 sherpa-onnx + SenseVoice 进行离线语音识别
    闪电说同款方案
    """

    def __init__(self, model_id: str = "sense-voice"):
        """
        初始化 ASR 引擎

        Args:
            model_id: 模型 ID (默认 sense-voice)
        """
        self.model_id = model_id
        self.model_manager = get_model_manager()
        self._recognizer = None

        # 检查模型
        if not self.model_manager.check_asr_model(model_id):
            logger.warning(f"ASR 模型 {model_id} 不存在，需要先下载")

        logger.info(f"ASR 引擎初始化完成 (模型: {model_id})")

    def load_model(self) -> bool:
        """
        加载 ASR 模型

        Returns:
            是否加载成功
        """
        if not self.model_manager.check_asr_model(self.model_id):
            logger.error(f"ASR 模型 {self.model_id} 不存在")
            return False

        try:
            import sherpa_onnx
            import os

            model_path = self.model_manager.get_model_path(ModelType.ASR, self.model_id)

            # v1.4.1 优化：优先使用 INT8 量化模型（速度提升 2-3x，内存减少 75%）
            model_file = model_path / "model.int8.onnx"
            if not model_file.exists():
                logger.warning("INT8 模型不存在，回退到 FP32 模型")
                model_file = model_path / "model.onnx"
            else:
                logger.info("✓ 使用 INT8 量化模型（性能优化模式）")

            # v1.4.1 优化：根据 CPU 核心数自动设置线程数
            cpu_count = os.cpu_count() or 1
            # v1.6.2 性能调优：打包环境下 4 线程在大多数 Mac 上平衡性最好
            num_threads = 4 if is_frozen() else max(1, min(cpu_count - 1, 8))
            logger.info(f"✓ 使用 {num_threads} 线程 (CPU核心数: {cpu_count}, 打包状态: {is_frozen()})")

            # v1.5.4: 从配置读取语言（默认 auto）。
            # 锁定单语种（如 zh）可显著降低同音误识 & 跨语言串扰，但失去语种自动切换能力
            valid_languages = {"auto", "zh", "en", "ja", "ko", "yue"}
            language = (get_settings().asr_language or "auto").strip().lower()
            if language not in valid_languages:
                logger.warning(f"⚠️ 无效的 asr.language={language!r}，回退为 'auto'。可选: {sorted(valid_languages)}")
                language = "auto"
            logger.info(f"✓ ASR 解码语言: {language}")

            # 使用 sherpa-onnx 1.12+ 的工厂方法创建 SenseVoice 识别器
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model_file),
                tokens=str(model_path / "tokens.txt"),
                language=language,  # v1.5.4: 可配置（auto/zh/en/ja/ko/yue）
                use_itn=True,  # v1.4.1 启用 ITN
                sample_rate=16000,
                feature_dim=80,
                decoding_method="greedy_search",
                debug=False,
                # v1.6.2 优先使用 cpu，CoreML 在 SenseVoice 打包时稳定性待验证
                provider="cpu",
                num_threads=num_threads,
            )

            logger.info("✓ ASR 模型加载成功 (优化配置：INT8 + 动态线程)")
            return True

        except ImportError:
            logger.error("sherpa_onnx 未安装，请先安装: pip install sherpa-onnx")
            return False
        except Exception as e:
            logger.error(f"加载 ASR 模型失败: {e}")
            return False

    def unload_model(self) -> None:
        """
        卸载 ASR 模型，释放内存

        用于应用长时间空闲时调用
        """
        if self._recognizer is not None:
            logger.info("正在卸载 ASR 模型...")
            try:
                # 尝试释放资源（具体取决于 sherpa_onnx 库的实现）
                self._recognizer = None
                logger.info("✓ ASR 模型已卸载")
            except Exception as e:
                logger.error(f"❌ 卸载模型失败: {e}")

    def recognize_file(self, audio_file: Path) -> Optional[str]:
        """
        识别音频文件

        Args:
            audio_file: 音频文件路径 (WAV 格式)

        Returns:
            识别文本
        """
        if self._recognizer is None:
            if not self.load_model():
                return None

        try:
            # 读取音频文件
            samples = self._load_audio_file(audio_file)
            if samples is None:
                return None

            # sherpa-onnx 1.12+ 使用 stream 模式
            stream = self._recognizer.create_stream()
            stream.accept_waveform(16000, samples)
            self._recognizer.decode_stream(stream)
            result = stream.result
            text = result.text.strip()

            logger.info(f"识别结果: {text}")
            return text if text else None

        except Exception as e:
            logger.error(f"识别音频失败: {e}")
            return None

    def recognize_bytes(self, audio_data: bytes) -> Optional[str]:
        """
        识别音频数据 (bytes)

        Args:
            audio_data: WAV 格式音频数据

        Returns:
            识别文本
        """
        if self._recognizer is None:
            if not self.load_model():
                return None

        try:
            import io

            # 将 bytes 转换为音频数组
            with io.BytesIO(audio_data) as wav_io:
                with wave.open(wav_io, "rb") as wav_file:
                    # 获取音频参数
                    frames = wav_file.getnframes()
                    sample_rate = wav_file.getframerate()
                    channels = wav_file.getnchannels()

                    # 读取音频数据
                    audio_bytes = wav_file.readframes(frames)
                    samples = np.frombuffer(audio_bytes, dtype=np.int16)

                    # 调试：检查音频数据
                    rms = np.sqrt(np.mean(samples.astype(np.float32) ** 2))
                    max_amp = np.max(np.abs(samples))
                    duration = frames / sample_rate

                    logger.info("ASR 输入音频: frames=%d, RMS=%.2f, Max=%.2f, 时长=%.2fs",
                               frames, rms, max_amp, duration)

                    # 检查音频是否太安静（静音）
                    if max_amp < 100:
                        raise ASRSilentError(f"音频信号太弱 (Max={max_amp} < 100)，请检查麦克风音量")

                    # 检查音频是否太短
                    if duration < 0.5:
                        raise ASREmptyResult(f"音频太短 ({duration:.2f}s < 0.5s)")

                    # 转换为 float32 并归一化
                    samples = samples.astype(np.float32) / 32768.0

                    # 如果是立体声，转换为单声道
                    if channels > 1:
                        samples = samples.reshape(-1, channels).mean(axis=1)

                    # 如果采样率不是 16kHz，重采样
                    if sample_rate != 16000:
                        # 简单重采样 (需要更好的方法可以用 resampy)
                        num_samples = int(len(samples) * 16000 / sample_rate)
                        samples = np.interp(
                            np.linspace(0, len(samples), num_samples),
                            np.arange(len(samples)),
                            samples
                        )

            # sherpa-onnx 1.12+ 使用 stream 模式
            stream = self._recognizer.create_stream()
            stream.accept_waveform(16000, samples)
            self._recognizer.decode_stream(stream)
            result = stream.result
            text = result.text.strip()

            if text:
                logger.info(f"识别结果: {text}")
                return text
            else:
                # 模型未识别出文字（但音频质量合格）
                raise ASREmptyResult("模型未识别出有效文字（可能是噪音/含糊说话）")

        except (ASRSilentError, ASREmptyResult):
            # 自定义异常重新抛出，让上层处理
            raise
        except Exception as e:
            # 其他异常包装后抛出
            raise RuntimeError(f"ASR 识别失败: {e}") from e

    def _load_audio_file(self, audio_file: Path) -> Optional[np.ndarray]:
        """
        加载音频文件

        Args:
            audio_file: 音频文件路径

        Returns:
            音频数组 (float32)
        """
        try:
            with wave.open(str(audio_file), "rb") as wf:
                frames = wf.getnframes()
                sample_rate = wf.getframerate()
                channels = wf.getnchannels()

                # 读取音频数据
                audio_bytes = wf.readframes(frames)
                samples = np.frombuffer(audio_bytes, dtype=np.int16)

                # 转换为 float32 并归一化
                samples = samples.astype(np.float32) / 32768.0

                # 如果是立体声，转换为单声道
                if channels > 1:
                    samples = samples.reshape(-1, channels).mean(axis=1)

                # 如果采样率不是 16kHz，重采样
                if sample_rate != 16000:
                    num_samples = int(len(samples) * 16000 / sample_rate)
                    samples = np.interp(
                        np.linspace(0, len(samples), num_samples),
                        np.arange(len(samples)),
                        samples
                    )

            return samples

        except Exception as e:
            logger.error(f"加载音频文件失败: {e}")
            return None

    def is_model_loaded(self) -> bool:
        """检查模型是否已加载"""
        return self._recognizer is not None


# ==================== 单例 ====================

_asr_engine = None


def get_asr_engine(model_id: str = "sense-voice") -> ASREngine:
    """获取全局 ASR 引擎实例"""
    global _asr_engine
    if _asr_engine is None:
        _asr_engine = ASREngine(model_id)
    return _asr_engine


# ==================== 使用示例 ====================

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    engine = get_asr_engine()

    # 测试识别
    test_audio = Path("test.wav")

    if test_audio.exists():
        text = engine.recognize_file(test_audio)
        print(f"识别文本: {text}")
    else:
        print(f"测试音频文件不存在: {test_audio}")
        print("请将测试音频命名为 test.wav 放在当前目录")
