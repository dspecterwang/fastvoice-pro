"""
restart_guard — Pro v2.0.6 PortAudio 死锁后的进程级自愈

历史经验（fastvoice v1.5.7/v1.5.8）：PortAudio 在 macOS 偶发 C 层互斥锁卡死，
进程内任何 `sd._terminate()` / `sd._initialize()` 都拿不到这把锁，reinit 必然超时。
v2.0.5 已经把 deadlock 检测做对了（_PA_UNHEALTHY），但救不回来。

v2.0.6 思路：检测到 unhealthy + 用户下次按键 → 写 restart marker → os.execv 原地
重启自身。重启后早期读 marker，跳过 LLM 重型 warmup（lazy load 顶上）。
跟 fastvoice 一贯的"小手术、不换器官"哲学一致：不引入子进程隔离、不换音频后端。

外部接口：
  - schedule_restart(reason: str)  # 触发重启（由 main.py 在按键被 fail-fast 时调）
  - consume_restart_marker() -> Optional[dict]  # main 启动早期调用，返回 marker 后立即删
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from config import get_storage_dir

logger = logging.getLogger(__name__)

_MARKER_FILE = get_storage_dir() / ".restart_marker.json"
_MARKER_TTL_SECONDS = 60.0  # 超过 1 分钟的 marker 视为 stale，忽略

_lock = threading.Lock()
_restart_in_progress = False


def _write_marker(reason: str) -> None:
    payload = {
        "reason": reason,
        "ts": time.time(),
        "pid_old": os.getpid(),
    }
    try:
        _MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        _MARKER_FILE.write_text(json.dumps(payload), encoding="utf-8")
        logger.info(f"📝 [restart_guard] marker 已写: {payload}")
    except Exception as e:
        logger.error(f"❌ [restart_guard] 写 marker 失败: {e}")


def consume_restart_marker() -> Optional[dict]:
    """
    main() 启动早期调用：
      - 不存在 → 返回 None
      - 存在且新鲜 → 返回 dict 并删除文件
      - 存在但过期 → 删除文件并返回 None
    永远不抛异常，失败返回 None。
    """
    try:
        if not _MARKER_FILE.exists():
            return None
        raw = _MARKER_FILE.read_text(encoding="utf-8")
        _MARKER_FILE.unlink(missing_ok=True)
        data = json.loads(raw)
        age = time.time() - float(data.get("ts", 0))
        if age > _MARKER_TTL_SECONDS:
            logger.info(f"🗑 [restart_guard] marker 过期 ({age:.1f}s)，忽略")
            return None
        logger.info(f"♻️ [restart_guard] 检测到自重启 marker: {data} (age={age:.1f}s)")
        return data
    except Exception as e:
        logger.error(f"❌ [restart_guard] 读 marker 失败: {e}")
        try:
            _MARKER_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return None


def schedule_restart(reason: str, pid_file_path: Optional[Path] = None) -> None:
    """
    触发自重启。
    - 写 marker
    - 通知用户
    - 删 pid file（避免新进程被 is_already_running 误判）
    - os.execv 原地替换当前进程映像
    成功不会返回；失败会 log 并返回。
    """
    global _restart_in_progress
    with _lock:
        if _restart_in_progress:
            logger.warning("⚠️ [restart_guard] 已有重启在进行中，跳过")
            return
        _restart_in_progress = True

    logger.warning("=" * 60)
    logger.warning(f"♻️ [restart_guard] 触发自重启: reason={reason}")
    logger.warning("=" * 60)

    _write_marker(reason)

    # 通知用户（best-effort，不阻塞）
    try:
        from core import notifier
        notifier.notify("FastVoice Pro", "麦克风死锁，应用正在自动重启…")
    except Exception:
        pass

    # 删 pid，避免单实例锁挡住新进程
    if pid_file_path is not None:
        try:
            pid_file_path.unlink(missing_ok=True)
            logger.info(f"🗑 [restart_guard] pid file 已删: {pid_file_path}")
        except Exception as e:
            logger.error(f"❌ [restart_guard] 删 pid file 失败: {e}")

    # 给 logger / 通知一点 flush 时间
    try:
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:
                pass
    except Exception:
        pass
    time.sleep(0.3)

    # os.execv：用相同解释器 + argv 替换当前进程映像
    # 打包环境（py2app）下 sys.executable 指向 bundle 内的 python，行为一致
    try:
        executable = sys.executable
        argv = [executable] + sys.argv
        logger.info(f"🚀 [restart_guard] execv: {executable} {sys.argv}")
        os.execv(executable, argv)
        # 不会到这里
    except Exception as e:
        logger.error(f"❌ [restart_guard] execv 失败: {e}")
        # 兜底：execv 失败也得让用户知道得手动重启
        try:
            from core import notifier
            notifier.notify("FastVoice Pro", "自动重启失败，请手动重启应用")
        except Exception:
            pass
        with _lock:
            _restart_in_progress = False
