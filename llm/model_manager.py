# -*- coding: utf-8 -*-
"""
LLM 模型管理：下载 / 校验 / 切换

模型存储位置：fastvoice-pro/models/llm/

下载源优先级：
  1. ModelScope（国内速度好）
  2. hf-mirror.com
  3. HuggingFace 主站

支持断点续传 + SHA256 校验。
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


@dataclass
class ModelSpec:
    name: str            # 用户友好名："Qwen2.5-1.5B-Q4"
    repo: str            # HF repo
    file: str            # GGUF 文件名
    size_bytes: int      # 期望大小（用于校验）
    sha256: Optional[str] = None  # 可选 SHA256
    description: str = ""


# 内置候选模型清单（与 BENCHMARK.md 对应）
BUILTIN_MODELS: List[ModelSpec] = [
    ModelSpec(
        name="Qwen2.5-0.5B-Q4",
        repo="Qwen/Qwen2.5-0.5B-Instruct-GGUF",
        file="qwen2.5-0.5b-instruct-q4_k_m.gguf",
        size_bytes=491_400_032,
        description="极速档，~400MB，M5 上 ~120 tok/s",
    ),
    ModelSpec(
        name="Qwen2.5-1.5B-Q4",
        repo="Qwen/Qwen2.5-1.5B-Instruct-GGUF",
        file="qwen2.5-1.5b-instruct-q4_k_m.gguf",
        size_bytes=1_117_320_736,
        description="标准档，~1.1GB，M5 上 ~80 tok/s（推荐）",
    ),
    ModelSpec(
        name="Qwen2.5-3B-Q4",
        repo="Qwen/Qwen2.5-3B-Instruct-GGUF",
        file="qwen2.5-3b-instruct-q4_k_m.gguf",
        size_bytes=2_104_932_768,
        description="质量档，~2.1GB，M5 上 ~50 tok/s",
    ),
    ModelSpec(
        name="Qwen3-1.7B-Q8",
        repo="Qwen/Qwen3-1.7B-GGUF",
        file="Qwen3-1.7B-Q8_0.gguf",
        size_bytes=1_834_426_016,
        description="新一代，~1.8GB（仅 Q8），M5 上 ~60 tok/s",
    ),
]

MIRRORS = [
    "https://hf-mirror.com",
    "https://huggingface.co",
]


class ModelManager:
    """LLM 模型生命周期管理"""

    def __init__(self, models_dir: Path):
        self._models_dir = Path(models_dir)
        self._models_dir.mkdir(parents=True, exist_ok=True)

    # ----- 公共 API -----

    def list_builtin(self) -> List[ModelSpec]:
        return list(BUILTIN_MODELS)

    def get_local_path(self, spec: ModelSpec) -> Path:
        """返回本地落盘路径（不保证存在）"""
        safe_repo = spec.repo.replace("/", "_")
        return self._models_dir / f"{safe_repo}_{spec.file}"

    def is_downloaded(self, spec: ModelSpec) -> bool:
        path = self.get_local_path(spec)
        if not path.exists():
            return False
        size = path.stat().st_size
        return size >= spec.size_bytes

    def list_local(self) -> List[Path]:
        """返回 models/llm 下所有 .gguf 文件"""
        return sorted(self._models_dir.glob("*.gguf"))

    def download(
        self,
        spec: ModelSpec,
        on_progress: Optional[callable] = None,
        max_retries: int = 5,
    ) -> bool:
        """
        下载模型（带断点续传 + 多镜像 fallback）

        Args:
            on_progress: 回调 (downloaded_bytes, total_bytes)

        Returns:
            True 成功（文件大小达到 spec.size_bytes 即视为成功）
        """
        target = self.get_local_path(spec)

        if self.is_downloaded(spec):
            logger.info("Model already downloaded: %s", target.name)
            return True

        try:
            import requests  # type: ignore
        except ImportError:
            logger.error("requests not installed")
            return False

        for mirror in MIRRORS:
            url = f"{mirror}/{spec.repo}/resolve/main/{spec.file}"
            for attempt in range(1, max_retries + 1):
                try:
                    cur_size = target.stat().st_size if target.exists() else 0
                    headers = {}
                    if cur_size > 0:
                        headers["Range"] = f"bytes={cur_size}-"

                    logger.info(
                        "Downloading %s from %s (attempt %d, resume=%d)",
                        spec.name, mirror, attempt, cur_size,
                    )
                    with requests.get(url, headers=headers, stream=True, timeout=30) as r:
                        if r.status_code not in (200, 206):
                            logger.warning("HTTP %d from %s", r.status_code, mirror)
                            continue

                        mode = "ab" if cur_size > 0 else "wb"
                        with open(target, mode) as f:
                            for chunk in r.iter_content(chunk_size=1024 * 1024):
                                if chunk:
                                    f.write(chunk)
                                    cur_size += len(chunk)
                                    if on_progress:
                                        try:
                                            on_progress(cur_size, spec.size_bytes)
                                        except Exception:
                                            pass

                    if self.is_downloaded(spec):
                        logger.info("Download complete: %s", target.name)
                        return True
                except Exception as e:
                    logger.warning("Download attempt failed: %s", e)
                    continue

        logger.error("All download attempts failed for %s", spec.name)
        return False

    def verify_sha256(self, spec: ModelSpec) -> bool:
        """SHA256 校验（仅当 spec.sha256 提供时生效）"""
        if spec.sha256 is None:
            return True
        path = self.get_local_path(spec)
        if not path.exists():
            return False
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        actual = h.hexdigest()
        if actual != spec.sha256:
            logger.error("SHA256 mismatch: expected %s, got %s", spec.sha256, actual)
            return False
        return True

    def remove(self, spec: ModelSpec) -> bool:
        path = self.get_local_path(spec)
        try:
            if path.exists():
                path.unlink()
                logger.info("Removed model: %s", path.name)
            return True
        except Exception as e:
            logger.error("Remove failed: %s", e)
            return False
