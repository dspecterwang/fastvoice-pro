# -*- coding: utf-8 -*-
"""
Mode 路由器：根据前台 App 自动选择 Mode
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


class ModeRouter:
    """根据前台 App / 用户快捷键决定使用哪个 Mode"""

    DEFAULT_MODE = "default"

    def __init__(self, prompt_builder):
        self._builder = prompt_builder
        self._workspace = None
        self._init_workspace()

    def _init_workspace(self):
        try:
            from AppKit import NSWorkspace  # type: ignore
            self._workspace = NSWorkspace.sharedWorkspace()
        except ImportError:
            logger.warning("NSWorkspace unavailable; auto-detect disabled")

    def get_active_mode(self, user_override: Optional[str] = None) -> str:
        """
        返回当前应使用的 Mode 名

        优先级：
            1. 用户主动指定（快捷键 / 浮窗）
            2. 前台 App 自动匹配
            3. default
        """
        if user_override and self._builder.get_mode(user_override):
            return user_override

        auto = self._auto_detect()
        if auto:
            return auto

        return self.DEFAULT_MODE

    def _auto_detect(self) -> Optional[str]:
        if self._workspace is None:
            return None

        try:
            front = self._workspace.frontmostApplication()
            bundle_id = str(front.bundleIdentifier() or "")
            app_name = str(front.localizedName() or "")
        except Exception as e:
            logger.debug("frontmost app detection failed: %s", e)
            return None

        for mode_name in self._builder.list_modes():
            cfg = self._builder.get_mode(mode_name)
            if cfg is None:
                continue
            if bundle_id and bundle_id in cfg.bundle_ids:
                return mode_name
            if app_name and app_name in cfg.app_names:
                return mode_name

        return None
