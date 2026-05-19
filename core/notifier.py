"""macOS 系统通知 — 非阻塞、永远不抛异常。

用于 bugfix-mic-stuck-2026-05-19：失败 session 给用户反馈
"""
import logging
import subprocess

logger = logging.getLogger(__name__)


def notify(title: str, message: str) -> None:
    """非阻塞 macOS 通知。优先 NSUserNotification，fallback osascript。
    任何异常都吞掉 — 通知失败不能影响主流程。
    """
    try:
        from Foundation import NSUserNotification, NSUserNotificationCenter
        n = NSUserNotification.alloc().init()
        n.setTitle_(title)
        n.setInformativeText_(message)
        NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(n)
        logger.debug(f"📢 [notifier] NSUserNotification: {title} | {message}")
        return
    except Exception:
        pass

    try:
        safe_title = title.replace('"', "'")
        safe_msg = message.replace('"', "'")
        subprocess.Popen(
            ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        logger.debug(f"📢 [notifier] osascript: {title} | {message}")
    except Exception as e:
        logger.warning(f"通知失败: {e}")
