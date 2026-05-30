# config/constants.py
# 常量定义

import platform
import sys
from pathlib import Path

# ==================== 项目信息 ====================
APP_NAME = "快人快语 Pro"
APP_NAME_EN = "FastVoicePro"
VERSION = "2.2.0"

# ==================== 路径配置 ====================
# 项目根目录
if getattr(sys, 'frozen', False):
    # 打包环境
    if hasattr(sys, '_MEIPASS'):
        # PyInstaller: sys._MEIPASS
        # 注意：PyInstaller 单文件模式下资源解压到临时目录，
        # 但如果是 .app 包，通常资源在 Contents/Resources
        # 这里假设是 .app 结构
        PROJECT_ROOT = Path(sys._MEIPASS)
        # 如果资源被手动放置在 .app/Contents/Resources 下，可能需要调整
        # 但通常 PyInstaller 会将 data 映射到 sys._MEIPASS 下
    else:
        # py2app: 可执行文件在 Contents/MacOS/FastVoice
        # 资源文件在 Contents/Resources
        PROJECT_ROOT = Path(sys.executable).parent.parent / "Resources"
else:
    # 开发环境
    PROJECT_ROOT = Path(__file__).parent.parent

# 各模块路径
CORE_DIR = PROJECT_ROOT / "core"
MODELS_DIR = PROJECT_ROOT / "models" / "models"
AUDIO_DIR = PROJECT_ROOT / "audio" / "recordings"
STORAGE_DIR = PROJECT_ROOT / "storage"
LOGS_DIR = PROJECT_ROOT / "logs"
CONFIG_DIR = PROJECT_ROOT / "config"
ASSETS_DIR = PROJECT_ROOT / "assets"

# 模型子目录
ASR_MODEL_DIR = MODELS_DIR / "asr"
TRANSLATION_MODEL_DIR = MODELS_DIR / "translation"

# ==================== 平台信息 ====================
PLATFORM = platform.system()
IS_MACOS = PLATFORM == "Darwin"
IS_WINDOWS = PLATFORM == "Windows"
IS_LINUX = PLATFORM == "Linux"

# ==================== 默认配置 ====================
# 快捷键默认值
# pynput 支持左右 Option 键辨别
# 左 Option 用于语音输入（一次按键）
# 右 Option 用于翻译（双击+长按）
DEFAULT_HOTKEYS = {
    "voice_input": "left_alt" if IS_MACOS else "right_ctrl",  # 左 Option 用于语音输入（macOS）
    "quick_translate": "right_alt" if IS_MACOS else "ctrl+shift+t",  # 右 Option 用于翻译（macOS）
}

# ==================== 快捷键预设选项 (v1.4.2) ====================
# 快捷键预设列表（用于设置界面下拉选择）
HOTKEY_PRESETS = {
    "macos": [
        ("left_alt", "左 Option (⌥)"),
        ("right_alt", "右 Option (⌥)"),
        ("left_ctrl", "左 Control (⌃)"),
        ("right_ctrl", "右 Control (⌃)"),
        ("left_cmd", "左 Command (⌘)"),
        ("right_cmd", "右 Command (⌘)"),
        ("fn", "Fn 键"),
    ],
    "windows": [
        ("right_ctrl", "右 Control"),
        ("ctrl+shift+t", "Ctrl+Shift+T"),
        ("capslock", "Caps Lock"),
        ("f6", "F6"),
        ("f7", "F7"),
        ("f8", "F8"),
    ]
}

# 快捷键触发模式
HOTKEY_MODES = [
    ("single_press", "一次长按", "按下开始录音，松开停止"),
    ("double_press", "两次按键", "双击后长按开始录音"),
]

# 默认快捷键配置（包含模式）- v1.4.2 新格式
DEFAULT_HOTKEY_CONFIG = {
    "voice_input": {
        "key": "left_alt" if IS_MACOS else "right_ctrl",
        "mode": "single_press"
    },
    "quick_translate": {
        "key": "right_alt" if IS_MACOS else "ctrl+shift+t",
        "mode": "double_press"
    }
}

# 音频默认配置
DEFAULT_AUDIO = {
    "sample_rate": 16000,
    "channels": 1,
    "chunk_duration": 29,  # 最大录音时长(秒)
    "vad_threshold": 500,  # VAD 静音阈值(毫秒)
    "vad_padding": 300,    # VAD 前后填充(毫秒)
}

# 翻译默认配置
DEFAULT_TRANSLATION = {
    "mode": "button",  # "direct" | "button"
    "target_language": "en",  # "en" | "zh"
    "source_language": "zh",  # "zh" | "en"
}

# 音频清理默认配置
DEFAULT_CLEANUP = {
    "enabled": True,
    "days": 7,  # 保留天数
}

# 文本处理默认配置
DEFAULT_TEXT_PROCESSING = {
    "use_ai": False,  # 默认不使用 AI，使用简单规则
    # v1.5.0: 标点恢复配置
    "use_punctuation_model": True,  # 是否使用 CT-Transformer 模型恢复标点
    "punctuation_model_path": "external/CT-Transformer-punctuation/cttpunctuator/src/onnx/punc.onnx",  # ONNX 模型路径
    "fallback_on_error": True,  # 模型失败时是否回退到规则方案（True 以确保兼容性）
}

# v2.1: 文本优化开关
DEFAULT_TEXT_OPTIMIZE = False

# ASR 语言选项
ASR_LANGUAGES = [
    ("auto", "自动检测"),
    ("zh", "中文"),
    ("en", "English"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("yue", "粵語"),
]
# 采样率选项
SAMPLE_RATES = [8000, 16000, 22050, 44100]
# LLM 模型
LLM_MODEL_RELATIVE_PATH = "models/llm/Qwen_Qwen3-1.7B-GGUF_Qwen3-1.7B-Q8_0.gguf"

# 文字注入默认配置
DEFAULT_INJECTION = {
    "method": "win32_native" if IS_WINDOWS else "clipboard",  # Windows 优先使用原生注入
}

# ==================== 模型信息 ====================
# ASR 模型 (sherpa-onnx + SenseVoice) - 闪电说同款方案
ASR_MODELS = {
    "sense-voice": {
        "name": "SenseVoice-small",
        "size": "700MB",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
        "format": "tar.bz2",
        "files": [
            "model.int8.onnx",
            "tokens.txt",
        ],
        "languages": ["zh", "en", "ja", "ko", "yue"],  # 支持的语言
    }
}

# 翻译模型
TRANSLATION_MODELS = {
    # MarianMT 专用翻译模型（推荐用于传统翻译）
    "marianmt-zh-en": {
        "name": "MarianMT 中文→英文",
        "size": "300MB",
        "model_id": "Helsinki-NLP/opus-mt-zh-en",
        "type": "marianmt",
        "direction": "zh-en",
        "requires_download": True,
    },
    "marianmt-en-zh": {
        "name": "MarianMT 英文→中文",
        "size": "300MB",
        "model_id": "Helsinki-NLP/opus-mt-en-zh",
        "type": "marianmt",
        "direction": "en-zh",
        "requires_download": True,
    },


}

# ==================== 语言配置 ====================
LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
}

LANGUAGE_PAIRS = [
    ("zh", "en"),  # 中文 → 英文
    ("en", "zh"),  # 英文 → 中文
]

# ==================== UI 配置 ====================
WINDOW_MIN_WIDTH = 600
WINDOW_MIN_HEIGHT = 500
SETTINGS_WINDOW_WIDTH = 700
SETTINGS_WINDOW_HEIGHT = 650

# ==================== 日志配置 ====================
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_LEVEL = "INFO"

# ==================== 其他常量 ====================
# 支持的快捷键修饰符
MODIFIER_KEYS = ["ctrl", "alt", "shift", "cmd", "win"]

# VAD 灵敏度范围
VAD_MIN_THRESHOLD = 200  # 毫秒
VAD_MAX_THRESHOLD = 2000  # 毫秒

# 自动清理天数范围
CLEANUP_MIN_DAYS = 1
CLEANUP_MAX_DAYS = 90

# ==================== 辅助函数 ====================


def get_config_path():
    """获取配置文件路径（打包环境使用用户目录）"""
    if is_frozen():
        # 打包环境：使用用户目录（可写）
        return get_user_config_path()
    else:
        # 开发环境：使用项目目录
        return CONFIG_DIR / "settings.json"


def get_log_path():
    """获取日志文件路径（打包环境使用用户目录）"""
    if is_frozen():
        # 打包环境：使用用户目录（可写）
        return get_user_log_path()
    else:
        # 开发环境：使用项目目录
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        return LOGS_DIR / f"{APP_NAME_EN}.log"


def ensure_directories():
    """确保所有必需的目录存在"""
    directories = [
        MODELS_DIR,
        ASR_MODEL_DIR,
        TRANSLATION_MODEL_DIR,
        AUDIO_DIR,
        STORAGE_DIR,
        LOGS_DIR,
    ]
    for directory in directories:
        directory.mkdir(parents=True, exist_ok=True)


# ==================== PyInstaller Bundle 支持 ====================


def get_bundle_resource_path(relative_path: str) -> Path:
    """
    获取打包后的资源路径

    支持 PyInstaller 和 py2app 打包后的路径解析:
    - 开发环境: 返回项目根目录下的相对路径
    - PyInstaller 打包后: 返回 Resources 目录下的相对路径
    - py2app 打包后: 返回 Resources 目录下的相对路径

    Args:
        relative_path: 相对路径，如 "models/models/asr/sense-voice"

    Returns:
        Path: 资源文件的完整路径
    """
    import sys
    from pathlib import Path

    if getattr(sys, 'frozen', False):
        # 打包后的环境
        # 1. 寻找 Contents/Resources 目录
        # PyInstaller onedir 模式下，executable 可能深藏在 Resources/python_backend/... 中
        # py2app 模式下，executable 在 Contents/MacOS/FastVoice
        
        exec_path = Path(sys.executable).resolve()
        bundle_path = None
        
        # 向上遍历寻找 Contents/Resources
        for parent in exec_path.parents:
            if parent.name == "Contents" and (parent / "Resources").exists():
                bundle_path = parent / "Resources"
                break
        
        if not bundle_path:
            # 回退策略：假设是 py2app 标准结构
            bundle_path = exec_path.parent.parent / "Resources"
            
        resource_path = bundle_path / relative_path
    else:
        # 开发环境
        resource_path = PROJECT_ROOT / relative_path

    return resource_path


def is_frozen() -> bool:
    """检查是否在打包环境中运行"""
    import sys
    return getattr(sys, 'frozen', False)


def get_user_data_dir() -> Path:
    """
    获取用户数据目录（用于设置、日志等可写文件）

    macOS: ~/Library/Application Support/FastVoice
    其他: ~/.fastvoice
    """
    import platform
    from pathlib import Path

    if IS_MACOS:
        # macOS: ~/Library/Application Support/FastVoice
        user_data = Path.home() / "Library" / "Application Support" / APP_NAME_EN
    else:
        # Linux/其他: ~/.fastvoice
        user_data = Path.home() / f".{APP_NAME_EN.lower()}"

    user_data.mkdir(parents=True, exist_ok=True)
    return user_data


def get_user_log_path() -> Path:
    """获取用户日志文件路径"""
    log_dir = get_user_data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{APP_NAME_EN}.log"


def get_user_config_path() -> Path:
    """获取用户配置文件路径"""
    return get_user_data_dir() / "settings.json"


def get_user_audio_dir() -> Path:
    """获取用户音频录制目录"""
    audio_dir = get_user_data_dir() / "audio" / "recordings"
    audio_dir.mkdir(parents=True, exist_ok=True)
    return audio_dir


def get_user_storage_dir() -> Path:
    """获取用户存储目录"""
    storage_dir = get_user_data_dir() / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    return storage_dir


def get_storage_dir() -> Path:
    """获取存储目录（打包环境使用用户目录）"""
    if is_frozen():
        # 打包环境：使用用户目录（可写）
        return get_user_storage_dir()
    else:
        # 开发环境：使用项目目录
        return STORAGE_DIR
    """获取用户存储目录"""
    storage_dir = get_user_data_dir() / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    return storage_dir


# 启动时确保目录存在
ensure_directories()
