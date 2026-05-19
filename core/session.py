"""Session 状态机 — bugfix-mic-stuck-2026-05-19

设计目标：
1. 不重复注入：每个 session 最多一次 _do_inject 调用
2. 不胡乱注入：状态非 ASR_DONE 拒绝注入
3. 闭环不依赖下次按键：终态明确，主程序按 state 决定流转
"""
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from threading import Lock
from typing import Optional

logger = logging.getLogger(__name__)


class SessionState(Enum):
    IDLE = "idle"
    RECORDING = "recording"      # 按下，正在采音
    FINALIZING = "finalizing"     # 松开，等 ASR
    ASR_DONE = "asr_done"         # ASR 出文本，可注入
    INJECTED = "injected"         # 终态：注入完成
    ABORTED = "aborted"           # 终态：异常失败
    CANCELLED = "cancelled"       # 终态：用户取消

    def is_terminal(self) -> bool:
        return self in (SessionState.INJECTED, SessionState.ABORTED, SessionState.CANCELLED)


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    state: SessionState = SessionState.IDLE
    injected_flag: bool = False
    abort_reason: str = ""
    text: str = ""
    created_ts: float = field(default_factory=time.time)
    _lock: Lock = field(default_factory=Lock)

    def transition(self, new_state: SessionState, reason: str = "") -> bool:
        """状态转移。终态不再转出。返回是否成功。"""
        with self._lock:
            if self.state.is_terminal():
                logger.debug(
                    f"⚠️ [Session {self.id}] 终态 {self.state.value}，拒绝转 {new_state.value}"
                )
                return False
            old = self.state
            self.state = new_state
            if reason:
                self.abort_reason = reason
            logger.info(f"🔄 [Session {self.id}] {old.value} → {new_state.value}"
                        + (f" ({reason})" if reason else ""))
            return True

    def try_mark_injected(self) -> bool:
        """幂等闸：仅 ASR_DONE 状态可获取注入许可。返回 True 时 caller 必须真注入。"""
        with self._lock:
            if self.state != SessionState.ASR_DONE:
                logger.warning(
                    f"⚠️ [Session {self.id}] 注入闸拒绝，state={self.state.value}"
                )
                return False
            if self.injected_flag:
                logger.warning(f"⚠️ [Session {self.id}] 注入闸拒绝（已注入过）")
                return False
            self.injected_flag = True
            return True


def new_session() -> Session:
    s = Session()
    logger.info(f"📝 [Session {s.id}] 创建")
    return s
