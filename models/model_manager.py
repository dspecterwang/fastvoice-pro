# models/model_manager.py
# 模型管理器 - 下载、缓存、检测

import logging
import os
import shutil
import tarfile
import threading
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests
from huggingface_hub import snapshot_download

from config import (
    ASR_MODEL_DIR, TRANSLATION_MODEL_DIR, ASR_MODELS, TRANSLATION_MODELS,
    get_bundle_resource_path, is_frozen, get_user_data_dir
)

logger = logging.getLogger(__name__)


class ModelType:
    """模型类型"""
    ASR = "asr"
    TRANSLATION = "translation"


class ModelManager:
    """
    模型管理器

    功能:
    - 模型下载 (支持进度回调)
    - 模型缓存管理
    - 模型检测和验证
    - 支持 Hugging Face 和直接 URL 下载
    """

    def __init__(self):
        self._download_threads: Dict[str, threading.Thread] = {}
        self._downloading: Dict[str, bool] = {}

        # 确保目录存在
        ASR_MODEL_DIR.mkdir(parents=True, exist_ok=True)
        TRANSLATION_MODEL_DIR.mkdir(parents=True, exist_ok=True)

        logger.info("模型管理器初始化完成")

    # ==================== ASR 模型管理 ====================

    def check_asr_model(self, model_id: str = "sense-voice") -> bool:
        """
        检查 ASR 模型是否存在

        优先检查 bundle 中的模型，如果不存在则检查用户目录

        Args:
            model_id: 模型 ID

        Returns:
            模型是否存在
        """
        if model_id not in ASR_MODELS:
            logger.warning(f"未知的 ASR 模型: {model_id}")
            return False

        # 优先检查 bundle 中的模型
        if is_frozen():
            bundle_model_path = get_bundle_resource_path(f"models/models/asr/{model_id}")
            if bundle_model_path.exists():
                required_files = ASR_MODELS[model_id].get("files", [])
                for file in required_files:
                    if not (bundle_model_path / file).exists():
                        return False
                logger.debug(f"ASR 模型存在于 bundle: {bundle_model_path}")
                return True

        # 检查用户目录中的模型
        model_path = ASR_MODEL_DIR / model_id
        if not model_path.exists():
            return False

        # 检查必需文件
        required_files = ASR_MODELS[model_id].get("files", [])
        for file in required_files:
            if not (model_path / file).exists():
                return False

        return True

    def download_asr_model(
        self,
        model_id: str = "sense-voice",
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """
        下载 ASR 模型

        Args:
            model_id: 模型 ID
            progress_callback: 进度回调 (current, total)

        Returns:
            是否下载成功
        """
        if model_id not in ASR_MODELS:
            logger.error(f"未知的 ASR 模型: {model_id}")
            return False

        # 检查是否已在下载
        if model_id in self._downloading and self._downloading[model_id]:
            logger.warning(f"模型 {model_id} 正在下载中")
            return False

        # 检查是否已存在
        if self.check_asr_model(model_id):
            logger.info(f"模型 {model_id} 已存在")
            return True

        # 启动下载线程
        thread = threading.Thread(
            target=self._download_asr_model_thread,
            args=(model_id, progress_callback),
        )
        thread.daemon = True
        thread.start()

        self._download_threads[model_id] = thread
        self._downloading[model_id] = True

        return True

    def _download_asr_model_thread(
        self,
        model_id: str,
        progress_callback: Optional[Callable[[int, int], None]],
    ) -> None:
        """ASR 模型下载线程"""
        try:
            model_info = ASR_MODELS[model_id]
            url = model_info.get("url")
            file_format = model_info.get("format", "zip")

            if url:
                # 根据格式选择解压方法
                if file_format == "tar.bz2":
                    self._download_tar_bz2(url, ASR_MODEL_DIR, model_id, progress_callback)
                else:
                    self._download_zip(url, ASR_MODEL_DIR, model_id, progress_callback)
            else:
                logger.error(f"模型 {model_id} 没有 URL")

        except Exception as e:
            logger.error(f"下载 ASR 模型失败 ({model_id}): {e}")

        finally:
            self._downloading[model_id] = False

    # ==================== 翻译模型管理 ====================

    def check_translation_model(self, model_id: str = "marianmt-zh-en") -> bool:
        """
        检查翻译模型是否存在

        优化: 优先检查 bundle 中的模型，如果不存在则检查用户目录

        Args:
            model_id: 模型 ID

        Returns:
            模型是否存在
        """
        if model_id not in TRANSLATION_MODELS:
            logger.warning(f"未知的翻译模型: {model_id}")
            return False

        # v1.6.2: 优先检查 bundle 中的模型 (修复打包后无法识别内置模型的问题)
        if is_frozen():
            bundle_model_path = get_bundle_resource_path(f"models/models/translation/{model_id}")
            if bundle_model_path.exists():
                # 检查必需 Core 文件
                required_files = ["config.json", "tokenizer_config.json"]
                all_files_exist = True
                for file in required_files:
                    if not (bundle_model_path / file).exists():
                        all_files_exist = False
                        break
                
                if all_files_exist:
                    # 检查权重文件
                    weight_patterns = ["model.safetensors", "pytorch_model.bin"]
                    has_weights = False
                    for pattern in weight_patterns:
                        if list(bundle_model_path.glob(pattern)):
                            has_weights = True
                            break
                    
                    if has_weights:
                        logger.debug(f"翻译模型存在于 bundle: {bundle_model_path}")
                        return True

        model_path = TRANSLATION_MODEL_DIR / model_id

        # 目录不存在
        if not model_path.exists():
            return False

        # 必需的核心文件
        required_files = [
            "config.json",
            "tokenizer_config.json",
        ]

        # 检查必需文件
        for file in required_files:
            if not (model_path / file).exists():
                logger.debug(f"模型检测失败: 缺少 {file}")
                return False

        # 检查模型权重文件（支持多种格式）
        weight_patterns = [
            "model.safetensors",
            "pytorch_model.bin",
            "model*.safetensors",  # sharded 模型
            "pytorch_model*.bin",  # sharded 模型
        ]

        has_weights = False
        for pattern in weight_patterns:
            if list(model_path.glob(pattern)):
                has_weights = True
                break

        if not has_weights:
            logger.debug(f"模型检测失败: 未找到模型权重文件")
            return False

        logger.debug(f"模型检测成功: {model_id}")
        return True

    def download_translation_model(
        self,
        model_id: str = "marianmt-zh-en",
        progress_callback: Optional[Callable[[int, int], None]] = None,
        finished_callback: Optional[Callable[[bool], None]] = None,
    ) -> bool:
        """
        下载翻译模型

        v1.5.2 修复：恢复异步下载，但使用回调通知结果

        Args:
            model_id: 模型 ID
            progress_callback: 进度回调
            finished_callback: 完成回调 (success) -> None

        Returns:
            是否开始下载（立即返回）
        """
        if model_id not in TRANSLATION_MODELS:
            logger.error(f"未知的翻译模型: {model_id}")
            return False

        # 检查是否已在下载
        if model_id in self._downloading and self._downloading[model_id]:
            logger.warning(f"模型 {model_id} 正在下载中")
            return False

        # 检查是否已存在
        if self.check_translation_model(model_id):
            logger.info(f"模型 {model_id} 已存在")
            return True

        # 标记为下载中
        self._downloading[model_id] = True

        # 启动下载线程
        thread = threading.Thread(
            target=self._download_translation_model_thread,
            args=(model_id, progress_callback, finished_callback),
        )
        thread.daemon = True
        thread.start()

        self._download_threads[model_id] = thread

        return True

    def _download_translation_model_thread(
        self,
        model_id: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        finished_callback: Optional[Callable[[bool], None]] = None,
    ) -> None:
        """
        翻译模型下载线程（异步执行）

        v1.5.2 修复：
        - 添加 finished_callback 参数
        - 正确处理异常并通知结果
        - 修复进度回调支持

        Args:
            model_id: 模型 ID
            progress_callback: 进度回调
            finished_callback: 完成回调 (success) -> None
        """
        success = False

        try:
            model_info = TRANSLATION_MODELS[model_id]
            model_name = model_info.get("model_id")

            if model_name:
                # 从 Hugging Face 下载
                success = self._download_from_huggingface(
                    model_name,
                    TRANSLATION_MODEL_DIR / model_id,
                    progress_callback,
                )
            else:
                logger.error(f"模型 {model_id} 没有 model_id")
                success = False

        except Exception as e:
            logger.error(f"下载翻译模型失败 ({model_id}): {e}")
            success = False

        finally:
            # 清理下载状态
            self._downloading[model_id] = False

            # v1.5.2: 通知调用方下载完成
            if finished_callback:
                try:
                    finished_callback(success)
                except Exception as cb_error:
                    logger.error(f"finished_callback 调用失败: {cb_error}")

    # ==================== 通用下载方法 ====================

    def _download_zip(
        self,
        url: str,
        target_dir: Path,
        model_id: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """
        下载并解压 ZIP 文件

        Args:
            url: 下载 URL
            target_dir: 目标目录
            model_id: 模型 ID
            progress_callback: 进度回调

        Returns:
            是否成功
        """
        try:
            # 下载 ZIP 文件
            zip_path = target_dir / f"{model_id}.zip"

            logger.info(f"开始下载: {url}")
            self._download_file(url, zip_path, progress_callback)

            # 解压
            logger.info(f"解压文件: {zip_path}")
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(target_dir)

            # 删除 ZIP 文件
            zip_path.unlink()

            logger.info(f"模型 {model_id} 下载完成")
            return True

        except Exception as e:
            logger.error(f"下载 ZIP 失败: {e}")
            return False

    def _download_tar_bz2(
        self,
        url: str,
        target_dir: Path,
        model_id: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """
        下载并解压 tar.bz2 文件

        Args:
            url: 下载 URL
            target_dir: 目标目录
            model_id: 模型 ID
            progress_callback: 进度回调

        Returns:
            是否成功
        """
        try:
            # 下载 tar.bz2 文件
            tar_path = target_dir / f"{model_id}.tar.bz2"

            logger.info(f"开始下载: {url}")
            self._download_file(url, tar_path, progress_callback)

            # 解压
            logger.info(f"解压文件: {tar_path}")
            with tarfile.open(tar_path, "r:bz2") as tf:
                # 创建模型目录
                model_path = target_dir / model_id
                model_path.mkdir(exist_ok=True)

                # 解压到模型目录
                for member in tf.getmembers():
                    # 跳过根目录，直接提取文件
                    member.name = member.name.split("/", 1)[-1] if "/" in member.name else member.name
                    if member.name:
                        tf.extract(member, model_path)

            # 删除 tar.bz2 文件
            tar_path.unlink()

            logger.info(f"模型 {model_id} 下载完成")
            return True

        except Exception as e:
            logger.error(f"下载 tar.bz2 失败: {e}")
            return False

    def _download_file(
        self,
        url: str,
        filepath: Path,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        """
        下载文件

        Args:
            url: 下载 URL
            filepath: 保存路径
            progress_callback: 进度回调 (current, total)
        """
        response = requests.get(url, stream=True)
        response.raise_for_status()

        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0

        with open(filepath, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)

                    if progress_callback and total_size > 0:
                        progress_callback(downloaded, total_size)

    def _download_from_huggingface(
        self,
        model_id: str,
        target_dir: Path,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> bool:
        """
        从 Hugging Face 下载模型

        v1.5.2 修复：添加进度回调支持

        Args:
            model_id: Hugging Face 模型 ID (如 "Helsinki-NLP/opus-mt-zh-en")
            target_dir: 目标目录
            progress_callback: 进度回调 (current, total)

        Returns:
            是否成功
        """
        try:
            target_dir.mkdir(parents=True, exist_ok=True)

            # 下载模型文件
            logger.info(f"从 Hugging Face 下载: {model_id}")

            # v1.5.2: 使用 huggingface_hub 的 snapshot_download
            from huggingface_hub import snapshot_download

            # v1.5.2: 简化的进度回调（在下载开始和结束时通知）
            # 由于 snapshot_download 不直接支持字节级进度，我们使用文件级进度
            downloaded_files = 0
            total_files_estimate = 5  # 预估 MarianMT 模型文件数量

            def update_progress():
                if progress_callback:
                    # 每下载一个文件报告一次进度
                    # 使用文件数作为进度估算
                    progress_callback(downloaded_files * 100, total_files_estimate * 100)

            snapshot_download(
                repo_id=model_id,
                local_dir=str(target_dir),
                local_dir_use_symlinks=False,
                resume_download=True,
            )

            # 下载完成后通知
            if progress_callback:
                progress_callback(100, 100)  # 完成

            logger.info(f"模型 {model_id} 下载完成")
            return True

        except Exception as e:
            logger.error(f"从 Hugging Face 下载失败: {e}")
            return False

    # ==================== 模型信息 ====================

    def get_model_path(self, model_type: str, model_id: str) -> Optional[Path]:
        """
        获取模型路径

        优先返回 bundle 中的模型路径，如果不存在则返回用户目录路径

        Args:
            model_type: 模型类型 ("asr" 或 "translation")
            model_id: 模型 ID

        Returns:
            模型路径
        """
        if is_frozen():
            # 打包环境，优先使用 bundle 中的模型
            if model_type == ModelType.ASR:
                bundle_path = get_bundle_resource_path(f"models/models/asr/{model_id}")
                if bundle_path.exists():
                    return bundle_path
                return ASR_MODEL_DIR / model_id
            elif model_type == ModelType.TRANSLATION:
                bundle_path = get_bundle_resource_path(f"models/models/translation/{model_id}")
                if bundle_path.exists():
                    return bundle_path
                return TRANSLATION_MODEL_DIR / model_id
        else:
            # 开发环境
            if model_type == ModelType.ASR:
                return ASR_MODEL_DIR / model_id
            elif model_type == ModelType.TRANSLATION:
                return TRANSLATION_MODEL_DIR / model_id
        return None

    def get_model_size(self, model_type: str, model_id: str) -> str:
        """
        获取模型大小

        Args:
            model_type: 模型类型
            model_id: 模型 ID

        Returns:
            模型大小描述
        """
        if model_type == ModelType.ASR:
            return ASR_MODELS.get(model_id, {}).get("size", "Unknown")
        elif model_type == ModelType.TRANSLATION:
            return TRANSLATION_MODELS.get(model_id, {}).get("size", "Unknown")
        return "Unknown"

    def is_downloading(self, model_id: str) -> bool:
        """检查模型是否正在下载"""
        return self._downloading.get(model_id, False)

    def list_models(self, model_type: str) -> List[str]:
        """
        列出指定类型的所有模型

        Args:
            model_type: 模型类型

        Returns:
            模型 ID 列表
        """
        if model_type == ModelType.ASR:
            return list(ASR_MODELS.keys())
        elif model_type == ModelType.TRANSLATION:
            return list(TRANSLATION_MODELS.keys())
        return []

    def delete_model(self, model_type: str, model_id: str) -> bool:
        """
        删除模型

        Args:
            model_type: 模型类型
            model_id: 模型 ID

        Returns:
            是否删除成功
        """
        try:
            model_path = self.get_model_path(model_type, model_id)
            if model_path and model_path.exists():
                import shutil
                shutil.rmtree(model_path)
                logger.info(f"模型 {model_id} 已删除")
                return True
            return False
        except Exception as e:
            logger.error(f"删除模型失败: {e}")
            return False


# ==================== 单例 ====================

_model_manager = None


def get_model_manager() -> ModelManager:
    """获取全局模型管理器实例"""
    global _model_manager
    if _model_manager is None:
        _model_manager = ModelManager()
    return _model_manager


# ==================== 使用示例 ====================

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    manager = get_model_manager()

    # 测试 ASR 模型
    print("检查 ASR 模型:", manager.check_asr_model("qwen-asr"))

    # 测试翻译模型
    print("检查翻译模型:", manager.check_translation_model("qwen2.5-1.5b"))

    # 列出所有模型
    print("ASR 模型:", manager.list_models("asr"))
    print("翻译模型:", manager.list_models("translation"))
