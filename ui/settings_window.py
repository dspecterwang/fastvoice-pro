# -*- coding: utf-8 -*-
"""
设置窗口 v2.1 — 侧边栏 + 内容区 + 集中样式

macOS 原生风格: SF Pro 字体, #f5f5f7 侧边栏, #007aff 选中蓝.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QComboBox, QCheckBox,
    QSpinBox, QGroupBox, QMessageBox, QListWidget, QListWidgetItem,
    QDialog, QScrollArea, QButtonGroup, QRadioButton,
    QFrame, QStackedWidget, QSizePolicy,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QFont

from config import (
    APP_NAME, APP_NAME_EN, VERSION, IS_MACOS,
    LANGUAGE_NAMES, HOTKEY_PRESETS, ASR_LANGUAGES,
    SAMPLE_RATES, LLM_MODEL_RELATIVE_PATH,
    get_settings, get_storage_dir, PROJECT_ROOT,
)
from core import AudioCapture
from storage import get_audio_manager

logger = logging.getLogger(__name__)

# ── 样式 ──────────────────────────────────────────────────

SIDEBAR = """
QListWidget {
    background: #f5f5f7;
    border: none;
    border-right: 1px solid #d2d2d7;
    font-size: 13px;
    outline: none;
    padding: 6px 0;
    min-width: 170px;
    max-width: 170px;
}
QListWidget::item {
    padding: 9px 18px;
    border-radius: 6px;
    margin: 1px 8px;
    color: #1d1d1f;
}
QListWidget::item:selected {
    background: #007aff;
    color: white;
}
QListWidget::item:hover:!selected {
    background: #e8e8ed;
}
"""

CONTENT = """
QGroupBox {
    font-weight: bold;
    border: 1px solid #d2d2d7;
    border-radius: 8px;
    margin-top: 14px;
    padding: 20px 16px 12px 16px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #1d1d1f;
}
"""

PAGE = """
QWidget#contentPage {
    background: white;
}
"""

BUTTON_PRIMARY = """
QPushButton {
    background: #007aff;
    color: white;
    border: none;
    border-radius: 6px;
    padding: 8px 20px;
    font-weight: 600;
    font-size: 13px;
}
QPushButton:hover { background: #0066d6; }
QPushButton:pressed { background: #0055b3; }
"""

BUTTON_WARN = """
QPushButton {
    background: #ff9500;
    color: white;
    border: none;
    border-radius: 6px;
    padding: 7px 16px;
    font-weight: 600;
    font-size: 12px;
}
QPushButton:hover { background: #e68600; }
"""

DESC_LABEL = "color: #86868b; font-size: 11px;"
SUCCESS_LABEL = "color: #34c759; font-size: 11px;"
WARN_LABEL = "color: #ff9500; font-size: 11px;"


# ── 页面基类 ─────────────────────────────────────────────

class _Page(QWidget):
    """所有设置页面基类，提供统一的白色背景和读取/保存钩子"""
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setObjectName("contentPage")
        self.setStyleSheet(PAGE)
        self.settings = settings
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        self._content_layout = layout

    def load(self): pass   # 子类覆盖
    def save(self): pass   # 子类覆盖


# ── General 页面 ──────────────────────────────────────────

class GeneralPage(_Page):
    def __init__(self, settings, parent=None):
        super().__init__(settings, parent)
        self._build()

    def _build(self):
        self._add_hotkey_section("语音输入", "voice")
        self._add_hotkey_section("快速翻译", "translate")
        self._add_separator()
        self._add_optimize_section()
        self._content_layout.addStretch()
        self._add_recover_btn()

    def _add_hotkey_section(self, title, key):
        grp = QGroupBox(title)
        grp.setStyleSheet(CONTENT)
        g = QGridLayout()
        g.setVerticalSpacing(8)
        combo = QComboBox()
        presets = HOTKEY_PRESETS["macos"] if IS_MACOS else HOTKEY_PRESETS["windows"]
        for k, label in presets:
            combo.addItem(label, k)
        g.addWidget(QLabel("快捷键"), 0, 0)
        g.addWidget(combo, 0, 1)
        group = QButtonGroup(self)
        single = QRadioButton("一次长按")
        double = QRadioButton("两次按键")
        group.addButton(single, 0)
        group.addButton(double, 1)
        g.addWidget(QLabel("触发方式"), 1, 0)
        g.addWidget(single, 1, 1)
        g.addWidget(double, 2, 1)
        grp.setLayout(g)
        self._content_layout.addWidget(grp)
        setattr(self, f"_{key}_combo", combo)
        setattr(self, f"_{key}_single", single)
        setattr(self, f"_{key}_double", double)

    def _add_optimize_section(self):
        grp = QGroupBox("文本处理")
        grp.setStyleSheet(CONTENT)
        g = QVBoxLayout()
        self._opt_check = QCheckBox("文本优化（LLM 格式化 + 自修正）")
        g.addWidget(self._opt_check)
        desc = QLabel("去口癖、修标点、识别列举并转为编号列表")
        desc.setStyleSheet(DESC_LABEL)
        g.addWidget(desc)
        grp.setLayout(g)
        self._content_layout.addWidget(grp)

    def _add_separator(self):
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #e5e5ea;")
        self._content_layout.addWidget(sep)

    def _add_recover_btn(self):
        btn = QPushButton("🔄 恢复快捷键监听")
        btn.setStyleSheet(BUTTON_WARN)
        btn.clicked.connect(self._recover)
        self._content_layout.addWidget(btn)

    def _recover(self):
        from core import get_hotkey_manager
        hm = get_hotkey_manager()
        if hm and hm.recover():
            QMessageBox.information(self, "完成", "快捷键监听已恢复")
        else:
            QMessageBox.warning(self, "失败", "无法恢复，请重启应用")

    def load(self):
        s = self.settings
        for key in ("voice", "translate"):
            combo = getattr(self, f"_{key}_combo")
            single = getattr(self, f"_{key}_single")
            double = getattr(self, f"_{key}_double")
            hk = s.voice_input_hotkey if key == "voice" else s.quick_translate_hotkey
            mode = s.voice_input_mode if key == "voice" else s.translate_mode
            for i in range(combo.count()):
                if combo.itemData(i) == hk:
                    combo.setCurrentIndex(i)
                    break
            if mode == "double_press":
                double.setChecked(True)
            else:
                single.setChecked(True)
        if hasattr(self, '_opt_check'):
            self._opt_check.setChecked(s.text_optimize_enabled)

    def save(self):
        s = self.settings
        changed = {}
        for key, sk, mk in [("voice", "voice_input", "voice_input"), ("translate", "quick_translate", "translate")]:
            combo = getattr(self, f"_{key}_combo")
            single = getattr(self, f"_{key}_single")
            mode = "double_press" if getattr(self, f"_{key}_double").isChecked() else "single_press"
            hk = combo.currentData()
            old_cfg = s.get(f"hotkeys.{sk}", {})
            old_hk = old_cfg.get("key") if isinstance(old_cfg, dict) else old_cfg
            old_mode = old_cfg.get("mode") if isinstance(old_cfg, dict) else "single_press"
            if old_hk != hk or old_mode != mode:
                s.set(f"hotkeys.{sk}", {"key": hk, "mode": mode})
                changed["hotkeys"] = True
        if hasattr(self, '_opt_check'):
            old = s.text_optimize_enabled
            s.text_optimize_enabled = self._opt_check.isChecked()
            if old != s.text_optimize_enabled:
                changed["text_optimize"] = True
        return changed


# ── Audio 页面 ────────────────────────────────────────────

class AudioPage(_Page):
    def __init__(self, settings, parent=None):
        super().__init__(settings, parent)
        self._build()

    def _build(self):
        # 麦克风
        grp1 = QGroupBox("麦克风")
        grp1.setStyleSheet(CONTENT)
        g1 = QGridLayout()
        self._mic_combo = QComboBox()
        self._refresh_mics()
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self._refresh_mics)
        g1.addWidget(QLabel("设备"), 0, 0)
        g1.addWidget(self._mic_combo, 0, 1)
        g1.addWidget(refresh_btn, 0, 2)
        grp1.setLayout(g1)
        self._content_layout.addWidget(grp1)

        # VAD + 采样率
        grp2 = QGroupBox("语音检测")
        grp2.setStyleSheet(CONTENT)
        g2 = QGridLayout()
        g2.addWidget(QLabel("VAD 灵敏度"), 0, 0)
        self._vad_spin = QSpinBox()
        self._vad_spin.setRange(200, 2000)
        self._vad_spin.setSuffix(" ms")
        g2.addWidget(self._vad_spin, 0, 1)
        g2.addWidget(QLabel("采样率"), 1, 0)
        self._rate_combo = QComboBox()
        for r in SAMPLE_RATES:
            self._rate_combo.addItem(f"{r} Hz", r)
        g2.addWidget(self._rate_combo, 1, 1)
        grp2.setLayout(g2)
        self._content_layout.addWidget(grp2)

        # ASR 语言
        grp3 = QGroupBox("识别语言")
        grp3.setStyleSheet(CONTENT)
        g3 = QGridLayout()
        self._lang_combo = QComboBox()
        for code, name in ASR_LANGUAGES:
            self._lang_combo.addItem(name, code)
        g3.addWidget(QLabel("ASR 语言"), 0, 0)
        g3.addWidget(self._lang_combo, 0, 1)
        desc = QLabel("切换后需重启应用生效")
        desc.setStyleSheet(WARN_LABEL)
        g3.addWidget(desc, 1, 0, 1, 2)
        grp3.setLayout(g3)
        self._content_layout.addWidget(grp3)
        self._content_layout.addStretch()

    def _refresh_mics(self):
        self._mic_combo.clear()
        for d in AudioCapture.list_devices():
            self._mic_combo.addItem(d["name"], d["index"])

    def load(self):
        s = self.settings
        self._vad_spin.setValue(s.vad_threshold)
        for i in range(self._rate_combo.count()):
            if self._rate_combo.itemData(i) == s.sample_rate:
                self._rate_combo.setCurrentIndex(i)
                break
        for i in range(self._lang_combo.count()):
            if self._lang_combo.itemData(i) == s.asr_language:
                self._lang_combo.setCurrentIndex(i)
                break
        # 麦克风设备匹配
        dev = s.microphone_device
        if dev:
            for i in range(self._mic_combo.count()):
                if self._mic_combo.itemText(i) == dev:
                    self._mic_combo.setCurrentIndex(i)
                    break

    def save(self):
        s = self.settings
        s.vad_threshold = self._vad_spin.value()
        s.sample_rate = self._rate_combo.currentData()
        s.asr_language = self._lang_combo.currentData()
        s.microphone_device = self._mic_combo.currentText()
        return {}


# ── Translation 页面 ──────────────────────────────────────

class TranslationPage(_Page):
    def __init__(self, settings, parent=None):
        super().__init__(settings, parent)
        self._build()

    def _build(self):
        grp = QGroupBox("翻译方向")
        grp.setStyleSheet(CONTENT)
        g = QVBoxLayout()
        self._dir_group = QButtonGroup(self)
        pairs = [
            ("zh2en", "中文 → 英文"),
            ("en2zh", "英文 → 中文"),
        ]
        for code, label in pairs:
            rb = QRadioButton(label)
            self._dir_group.addButton(rb)
            g.addWidget(rb)
            setattr(self, f"_dir_{code}", rb)
        grp.setLayout(g)
        self._content_layout.addWidget(grp)

        # LLM 状态
        grp2 = QGroupBox("翻译引擎")
        grp2.setStyleSheet(CONTENT)
        g2 = QVBoxLayout()
        self._llm_label = QLabel()
        self._llm_label.setStyleSheet(DESC_LABEL)
        self._update_llm_status()
        g2.addWidget(self._llm_label)
        grp2.setLayout(g2)
        self._content_layout.addWidget(grp2)
        self._content_layout.addStretch()

    def _update_llm_status(self):
        path = PROJECT_ROOT / LLM_MODEL_RELATIVE_PATH
        if path.exists():
            size = path.stat().st_size / (1024**3)
            self._llm_label.setText(f"Qwen3-1.7B ({size:.1f}GB) — 就绪")
            self._llm_label.setStyleSheet(SUCCESS_LABEL)
        else:
            self._llm_label.setText("LLM 模型未找到")
            self._llm_label.setStyleSheet(WARN_LABEL)

    def load(self):
        dir_map = {
            "zh2en": getattr(self, "_dir_zh2en", None),
            "en2zh": getattr(self, "_dir_en2zh", None),
        }
        cur = self.settings.translate_direction
        rb = dir_map.get(cur)
        if rb:
            rb.setChecked(True)
        elif hasattr(self, "_dir_zh2en"):
            getattr(self, "_dir_zh2en").setChecked(True)

    def save(self):
        if hasattr(self, "_dir_zh2en") and getattr(self, "_dir_zh2en").isChecked():
            self.settings.translate_direction = "zh2en"
        elif hasattr(self, "_dir_en2zh") and getattr(self, "_dir_en2zh").isChecked():
            self.settings.translate_direction = "en2zh"


# ── Advanced 页面 ─────────────────────────────────────────

class AdvancedPage(_Page):
    def __init__(self, settings, parent=None):
        super().__init__(settings, parent)
        self._build()

    def _build(self):
        # 注入方式
        grp1 = QGroupBox("文字注入")
        grp1.setStyleSheet(CONTENT)
        g1 = QGridLayout()
        self._inj_combo = QComboBox()
        from core.text_injector import TextInjector
        names = {"clipboard": "剪贴板", "typing": "模拟键入 (仅英文)", "win32_native": "Windows 原生"}
        for m in TextInjector().get_available_methods():
            self._inj_combo.addItem(names.get(m, m), m)
        g1.addWidget(QLabel("注入方式"), 0, 0)
        g1.addWidget(self._inj_combo, 0, 1)
        grp1.setLayout(g1)
        self._content_layout.addWidget(grp1)

        # 音频清理
        grp2 = QGroupBox("音频管理")
        grp2.setStyleSheet(CONTENT)
        g2 = QGridLayout()
        self._cleanup_cb = QCheckBox("自动清理")
        g2.addWidget(self._cleanup_cb, 0, 0)
        self._cleanup_days = QSpinBox()
        self._cleanup_days.setRange(1, 90)
        self._cleanup_days.setSuffix(" 天")
        g2.addWidget(self._cleanup_days, 0, 1)
        btn1 = QPushButton("立即清理")
        btn1.clicked.connect(self._do_cleanup)
        g2.addWidget(btn1, 0, 2)
        btn2 = QPushButton("查看文件...")
        btn2.clicked.connect(self._show_files)
        g2.addWidget(btn2, 0, 3)
        self._audio_stats = QLabel()
        self._audio_stats.setStyleSheet(DESC_LABEL)
        g2.addWidget(self._audio_stats, 1, 0, 1, 4)
        grp2.setLayout(g2)
        self._content_layout.addWidget(grp2)

        # 日志
        grp3 = QGroupBox("日志")
        grp3.setStyleSheet(CONTENT)
        g3 = QHBoxLayout()
        self._log_label = QLabel()
        self._log_label.setStyleSheet(DESC_LABEL)
        g3.addWidget(self._log_label)
        btn3 = QPushButton("清空")
        btn3.clicked.connect(self._clear_logs)
        g3.addWidget(btn3)
        grp3.setLayout(g3)
        self._content_layout.addWidget(grp3)
        self._content_layout.addStretch()

    def load(self):
        s = self.settings
        for i in range(self._inj_combo.count()):
            if self._inj_combo.itemData(i) == s.injection_method:
                self._inj_combo.setCurrentIndex(i)
                break
        self._cleanup_cb.setChecked(s.cleanup_enabled)
        self._cleanup_days.setValue(s.cleanup_days)
        self._refresh_audio_stats()
        self._refresh_log_stats()

    def save(self):
        s = self.settings
        s.injection_method = self._inj_combo.currentData()
        s.cleanup_enabled = self._cleanup_cb.isChecked()
        s.cleanup_days = self._cleanup_days.value()
        return {}

    def _refresh_audio_stats(self):
        mgr = get_audio_manager()
        size = mgr.get_total_size() / (1024*1024)
        count = mgr.get_file_count()
        self._audio_stats.setText(f"存储: {size:.1f} MB ({count} 个文件)")

    def _refresh_log_stats(self):
        d = Path("logs")
        if d.exists():
            files = list(d.glob("*.log"))
            size = sum(f.stat().st_size for f in files) / (1024*1024)
            self._log_label.setText(f"日志: {len(files)} 个文件, {size:.1f} MB")
        else:
            self._log_label.setText("日志: 无")

    def _do_cleanup(self):
        days = self._cleanup_days.value()
        mgr = get_audio_manager()
        count = mgr.delete_by_days(days)
        QMessageBox.information(self, "完成", f"已删除 {count} 个文件")
        self._refresh_audio_stats()

    def _show_files(self):
        dlg = AudioListDialog(get_audio_manager(), self)
        dlg.exec()
        self._refresh_audio_stats()

    def _clear_logs(self):
        d = Path("logs")
        if d.exists():
            for f in d.glob("*.log"):
                f.write_text("")
        QMessageBox.information(self, "完成", "日志已清空")
        self._refresh_log_stats()


# ── About 页面 ────────────────────────────────────────────

class AboutPage(_Page):
    def __init__(self, settings, parent=None):
        super().__init__(settings, parent)
        self._build()

    def _build(self):
        title = QLabel(f"{APP_NAME}")
        title.setFont(QFont("SF Pro", 20, QFont.Weight.Bold))
        self._content_layout.addWidget(title)

        ver = QLabel(f"版本 {VERSION}")
        ver.setStyleSheet("color: #86868b; font-size: 13px;")
        self._content_layout.addWidget(ver)

        self._content_layout.addSpacing(16)

        # LLM 状态
        grp = QGroupBox("模型信息")
        grp.setStyleSheet(CONTENT)
        g = QVBoxLayout()
        self._llm_label = QLabel()
        self._llm_label.setStyleSheet(DESC_LABEL)
        g.addWidget(self._llm_label)
        asr_label = QLabel("ASR: SenseVoice-small (sherpa-onnx)")
        asr_label.setStyleSheet(DESC_LABEL)
        g.addWidget(asr_label)
        grp.setLayout(g)
        self._content_layout.addWidget(grp)

        self._content_layout.addStretch()

        footnote = QLabel("macOS · 本地运行 · 零网络依赖")
        footnote.setStyleSheet("color: #c7c7cc; font-size: 10px;")
        self._content_layout.addWidget(footnote)

    def load(self):
        path = PROJECT_ROOT / LLM_MODEL_RELATIVE_PATH
        if path.exists():
            size = path.stat().st_size / (1024**3)
            self._llm_label.setText(f"LLM: Qwen3-1.7B GGUF ({size:.1f}GB) — 已就绪")
            self._llm_label.setStyleSheet(SUCCESS_LABEL)
        else:
            self._llm_label.setText("LLM: 未下载")
            self._llm_label.setStyleSheet(WARN_LABEL)


# ── 音频列表对话框（保留不动）─────────────────────────────

class AudioListDialog(QDialog):
    def __init__(self, audio_manager, parent=None):
        super().__init__(parent)
        self.audio_manager = audio_manager
        self.setWindowTitle("音频文件管理")
        self.setMinimumSize(700, 500)
        self._setup_ui()
        self._load_files()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        mgr = self.audio_manager
        size_mb = mgr.get_total_size() / (1024*1024)
        layout.addWidget(QLabel(f"存储: {size_mb:.1f} MB ({mgr.get_file_count()} 个文件)"))
        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        layout.addWidget(self.file_list)
        bl = QHBoxLayout()
        for text, slot in [("全选", self._select_all), ("反选", self._invert), ("删除选中", self._delete), ("打开文件夹", self._open_dir)]:
            b = QPushButton(text)
            b.clicked.connect(slot)
            bl.addWidget(b)
        layout.addLayout(bl)

    def _load_files(self):
        self.file_list.clear()
        files = self.audio_manager.list_audio_files()
        if not files:
            self.file_list.addItem("无音频文件")
            return
        for f in files:
            item = QListWidgetItem(f"{f.name} | {f.size_mb:.2f} MB | {f.created_time:%Y-%m-%d %H:%M}")
            item.setData(Qt.ItemDataRole.UserRole, f.path)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.file_list.addItem(item)

    def _select_all(self):
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)

    def _invert(self):
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked)

    def _delete(self):
        paths = []
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                p = item.data(Qt.ItemDataRole.UserRole)
                if p:
                    paths.append(p)
        if not paths:
            QMessageBox.information(self, "提示", "请选择文件")
            return
        if QMessageBox.question(self, "确认", f"删除 {len(paths)} 个文件？") == QMessageBox.StandardButton.Yes:
            self.audio_manager.delete_files(paths)
            self._load_files()

    def _open_dir(self):
        d = str(self.audio_manager.audio_dir)
        subprocess.run(["open", d] if IS_MACOS else ["explorer", d])


# ── 设置窗口外壳 ──────────────────────────────────────────

class SettingsWindow(QWidget):
    def __init__(self, apply_callback=None):
        super().__init__()
        self.settings = get_settings()
        self._apply_callback = apply_callback
        self._pages: dict[str, _Page] = {}
        self._init_ui()

    def _init_ui(self):
        self.setWindowTitle(f"{APP_NAME} 设置")
        self.resize(720, 520)
        self.setMinimumSize(640, 440)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 侧边栏
        self._sidebar = QListWidget()
        self._sidebar.setStyleSheet(SIDEBAR)
        items = [
            ("general", "通用"),
            ("audio", "音频"),
            ("translation", "翻译"),
            ("advanced", "高级"),
            ("about", "关于"),
        ]
        for key, label in items:
            self._sidebar.addItem(label)
        self._sidebar.setCurrentRow(0)
        self._sidebar.currentRowChanged.connect(self._on_nav)
        root.addWidget(self._sidebar)

        # 内容区
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: white; border: none; }")

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: white;")

        # 创建页面
        page_classes = {
            "general": GeneralPage,
            "audio": AudioPage,
            "translation": TranslationPage,
            "advanced": AdvancedPage,
            "about": AboutPage,
        }
        for key, cls in page_classes.items():
            page = cls(self.settings)
            self._pages[key] = page
            self._stack.addWidget(page)

        scroll.setWidget(self._stack)
        right.addWidget(scroll)

        # 底部按钮
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(16, 8, 16, 12)
        btn_row.addStretch()
        save_btn = QPushButton("保存")
        save_btn.setStyleSheet(BUTTON_PRIMARY)
        save_btn.clicked.connect(self._save)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.close)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        right.addLayout(btn_row)

        root.addLayout(right, 1)

    def _on_nav(self, index):
        self._stack.setCurrentIndex(index)
        key = list(self._pages.keys())[index]
        self._pages[key].load()

    def showEvent(self, event):
        super().showEvent(event)
        # 每次打开刷新当前页面
        idx = self._stack.currentIndex()
        key = list(self._pages.keys())[idx]
        self._pages[key].load()

    def closeEvent(self, event):
        self.hide()
        event.ignore()

    def _save(self):
        all_changed = {}
        for page in self._pages.values():
            all_changed.update(page.save() or {})
        self.settings.save()

        if self._apply_callback and all_changed:
            try:
                ok = self._apply_callback(all_changed)
                msg = "设置已保存并生效" if ok else "设置已保存，部分需重启生效"
            except Exception:
                msg = "设置已保存，部分需重启生效"
            QMessageBox.information(self, "完成", msg)
        else:
            QMessageBox.information(self, "完成", "设置已保存")
