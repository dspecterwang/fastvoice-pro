# core/text_postprocessor.py
# 文本后处理模块 - 基于 pangu.py 设计理念

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

# ==================== CJK 字符定义（参考 pangu.py）====================
CJK = r'\u2e80-\u2eff\u2f00-\u2fdf\u3040-\u309f\u30a0-\u30fa\u30fc-\u30ff\u3100-\u312f\u3200-\u32ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff'
ANY_CJK = re.compile(r'[{CJK}]'.format(CJK=CJK))


class TextPostProcessor:
    """
    文本后处理器 - 基于 pangu.py 设计理念的完全重写版本

    v1.5.0 更新：
    - 移除所有标点符号添加规则（改用 CT-Transformer 模型）
    - 保留文本清理、空格规则、英文大小写等功能

    核心理念：
    1. 使用 CJK 字符的完整 Unicode 范围
    2. 精心设计的正则表达式序列处理各种边界
    3. 按顺序应用规则，避免规则冲突
    4. 保留语音识别特有的处理逻辑
    """

    def __init__(self, enable_filler_removal: bool = True):
        """
        初始化文本后处理器

        Args:
            enable_filler_removal: 是否启用语气词去除
        """
        self.enable_filler_removal = enable_filler_removal

        # ==================== pangu.py 风格的正则表达式 ====================
        # CJK 与英文/数字/符号的边界
        self._cjk_ans = re.compile('([{CJK}])([A-Za-z0-9@\\$%\\^&\\*\\-\\+\\\\=\\|/])'.format(CJK=CJK))
        self._ans_cjk = re.compile('([A-Za-z0-9~\\!\\$%\\^&\\*\\-\\+\\\\=\\|;:,\\./\\?])([{CJK}])'.format(CJK=CJK))

        # CJK 与操作符
        self._cjk_operator_ans = re.compile('([{CJK}])([\\+\\-\\*\\/=&\\|<>])([A-Za-z0-9])'.format(CJK=CJK))
        self._ans_operator_cjk = re.compile('([A-Za-z0-9])([\\+\\-\\*\\/=&\\|<>])([{CJK}])'.format(CJK=CJK))

        # CJK 与括号
        self._cjk_left_bracket = re.compile('([{CJK}])([\\(\\[\\{{<>\u201c])'.format(CJK=CJK))
        self._right_bracket_cjk = re.compile('([\\)\\]\\}}<>\u201d])([{CJK}])'.format(CJK=CJK))
        self._an_left_bracket = re.compile(r'([A-Za-z0-9])([\(\[\{])')
        self._right_bracket_an = re.compile(r'([\)\]\}])([A-Za-z0-9])')

        # CJK 与引号
        self._cjk_quote = re.compile('([{CJK}])([`"\u05f4])'.format(CJK=CJK))
        self._quote_cjk = re.compile('([`"\u05f4])([{CJK}])'.format(CJK=CJK))

        # ==================== 语音识别特有的处理 ====================
        # 逐字母拼写修复（pangu.py 没有这个功能）
        # 使用 lookaround 而不是 \b，因为 \b 在 CJK 字符前不工作
        self._letter_spacing_pattern = re.compile(r'(?<![a-zA-Z])[a-z](?: [a-z]){1,5}(?![a-z])', re.IGNORECASE)

        # 英文大小写映射（2025年术语）
        self._english_capitalization = self._build_english_terms()

        # v1.5.4: 把 80+ 词条编译成一条 alternation 正则，单次扫描完成替换。
        # 旧版：每词条一次 re.sub → O(N×len(text))；新版：一次 re.sub → O(len(text))
        # 按长度降序排列保证最长匹配优先（避免 "GPT" 抢占 "GPT4"）
        if self._english_capitalization:
            sorted_keys = sorted(self._english_capitalization.keys(), key=len, reverse=True)
            self._english_terms_pattern = re.compile(
                r'\b(' + '|'.join(re.escape(k) for k in sorted_keys) + r')\b',
                re.IGNORECASE,
            )
        else:
            self._english_terms_pattern = None

        # ==================== 填充词处理 ====================
        self._sentence_initial_fillers = [
            re.compile(r'^嗯嗯\s*'), re.compile(r'^啊啊\s*'), re.compile(r'^呃呃\s*'),
            re.compile(r'^那个那个\s*'), re.compile(r'^这个这个\s*'),
        ]
        self._sentence_final_fillers = [
            re.compile(r'啊$'), re.compile(r'呀$'), re.compile(r'哦$'),
        ]

        logger.info("文本后处理器初始化完成 (基于 pangu.py 设计，标点功能已移除)")

    def _build_english_terms(self) -> dict:
        """构建英文术语字典"""
        return {
            # AI/ML (2025)
            'ai': 'AI', 'ml': 'ML', 'nlp': 'NLP', 'llm': 'LLM',
            'chatgpt': 'ChatGPT', 'gpt': 'GPT', 'claude': 'Claude',
            'llama': 'LLaMA', 'mistral': 'Mistral', 'gemini': 'Gemini',
            'rag': 'RAG', 'agi': 'AGI', 'transformer': 'Transformer',
            'bert': 'BERT', 'langchain': 'LangChain', 'openai': 'OpenAI',
            'huggingface': 'HuggingFace', 'cohere': 'Cohere', 'anthropic': 'Anthropic',

            # 开发工具
            'api': 'API', 'sdk': 'SDK', 'ui': 'UI', 'ux': 'UX',
            'http': 'HTTP', 'https': 'HTTPS', 'tcp': 'TCP', 'udp': 'UDP',
            'ssh': 'SSH', 'ssl': 'TLS', 'ftp': 'FTP', 'dns': 'DNS',
            'url': 'URL', 'uri': 'URI', 'json': 'JSON', 'yaml': 'YAML',
            'xml': 'XML', 'html': 'HTML', 'css': 'CSS', 'sql': 'SQL',
            'markdown': 'Markdown', 'regex': 'Regex', 'rest': 'REST',
            'graphql': 'GraphQL', 'grpc': 'gRPC', 'websocket': 'WebSocket',

            # 编程语言
            'python': 'Python', 'java': 'Java', 'javascript': 'JavaScript',
            'typescript': 'TypeScript', 'golang': 'Golang', 'rust': 'Rust',
            'cpp': 'C++', 'csharp': 'C#', 'php': 'PHP', 'swift': 'Swift',
            'kotlin': 'Kotlin', 'scala': 'Scala', 'ruby': 'Ruby', 'go': 'Go',
            'matlab': 'MATLAB', 'r': 'R', 'julia': 'Julia', 'lua': 'Lua',

            # 框架和库
            'react': 'React', 'vue': 'Vue', 'angular': 'Angular',
            'django': 'Django', 'flask': 'Flask', 'fastapi': 'FastAPI',
            'spring': 'Spring', 'express': 'Express', 'nest': 'Nest',
            'nextjs': 'Next.js', 'nuxtjs': 'Nuxt.js', 'vite': 'Vite',
            'webpack': 'Webpack', 'vite': 'Vite', 'babel': 'Babel',
            'numpy': 'NumPy', 'pandas': 'Pandas', 'tensorflow': 'TensorFlow',
            'pytorch': 'PyTorch', 'keras': 'Keras', 'scikit': 'Scikit',

            # 云服务和工具
            'docker': 'Docker', 'kubernetes': 'Kubernetes', 'k8s': 'K8s',
            'aws': 'AWS', 'azure': 'Azure', 'gcp': 'GCP', 'aliyun': 'Aliyun',
            'nginx': 'Nginx', 'apache': 'Apache', 'mysql': 'MySQL',
            'mongodb': 'MongoDB', 'redis': 'Redis', 'postgresql': 'PostgreSQL',
            'sqlite': 'SQLite', 'elasticsearch': 'Elasticsearch',
            'git': 'Git', 'github': 'GitHub', 'gitlab': 'GitLab',
            'bitbucket': 'Bitbucket', 'gitee': 'Gitee',
            'jenkins': 'Jenkins', 'travis': 'Travis', 'circleci': 'CircleCI',
            'terraform': 'Terraform', 'ansible': 'Ansible', 'puppet': 'Puppet',

            # 系统和平台
            'ios': 'iOS', 'android': 'Android', 'linux': 'Linux',
            'windows': 'Windows', 'macos': 'macOS', 'ubuntu': 'Ubuntu',
            'debian': 'Debian', 'centos': 'CentOS', 'redhat': 'RedHat',
            'fedora': 'Fedora', 'arch': 'Arch', 'gentoo': 'Gentoo',
            'unix': 'Unix', 'posix': 'POSIX', 'gnu': 'GNU',

            # 开发平台
            'vscode': 'VS Code', 'visualstudio': 'Visual Studio',
            'xcode': 'Xcode', 'androidstudio': 'Android Studio',
            'intellij': 'IntelliJ', 'pycharm': 'PyCharm', 'webstorm': 'WebStorm',
            'sublime': 'Sublime', 'atom': 'Atom', 'vim': 'Vim', 'emacs': 'Emacs',

            # 常见缩写
            'ok': 'OK', 'cpu': 'CPU', 'gpu': 'GPU', 'ram': 'RAM',
            'ssd': 'SSD', 'usb': 'USB', 'vpn': 'VPN', 'cdn': 'CDN',
            'ceo': 'CEO', 'cto': 'CTO', 'cfo': 'CFO', 'coo': 'COO',
            'kpi': 'KPI', 'roi': 'ROI', 'qa': 'QA', 'pm': 'PM',
            'hr': 'HR', 'it': 'IT', 'r&d': 'R&D', 'b2b': 'B2B',
            'b2c': 'B2C', 'o2o': 'O2O', 'saas': 'SaaS', 'paas': 'PaaS',
            'iaas': 'IaaS', 'api': 'API', 'sdk': 'SDK', 'ide': 'IDE',

            # 社交和媒体
            'facebook': 'Facebook', 'twitter': 'Twitter', 'instagram': 'Instagram',
            'linkedin': 'LinkedIn', 'youtube': 'YouTube', 'tiktok': 'TikTok',
            'wechat': 'WeChat', 'telegram': 'Telegram', 'discord': 'Discord',
            'slack': 'Slack', 'zoom': 'Zoom', 'teams': 'Teams',

            # 其他常见词
            'wifi': 'Wi-Fi', 'wi-fi': 'Wi-Fi', 'bluetooth': 'Bluetooth', 'nfc': 'NFC',
            'qr': 'QR', 'pdf': 'PDF', 'csv': 'CSV', 'txt': 'TXT',
            'email': 'email', 'ios': 'iOS', 'ipad': 'iPad', 'iphone': 'iPhone',
        }

    def process(self, text: str) -> str:
        """
        处理文本的主入口

        处理流程（基于 pangu.py 理念）：
        1. 去除填充词
        2. 修复逐字母拼写
        3. 转换序数词（第X → 第X中文）
        4. 转换中文数字
        5. 应用 pangu 风格的空格规则
        6. 修复英文大小写

        注意：标点符号添加已移除，使用 PunctuationRestorer 模型
        """
        if not text:
            return text

        # 预处理
        text = text.strip()
        if not text:
            return text

        result = text

        # 步骤1: 去除填充词
        if self.enable_filler_removal:
            result = self._remove_fillers(result)

        # 步骤1.5: 修复常见识别错误
        result = self._fix_common_asr_errors(result)

        # 步骤1.6: 用户词典近音/同音替换（在数字转换前，避免词典里的"一"被误转）
        try:
            from core.user_dict import get_user_dict
            result = get_user_dict().apply(result)
        except Exception as e:
            logger.debug(f"用户词典应用失败: {e}")

        # 步骤2: 修复逐字母拼写（语音识别特有）
        result = self._fix_letter_spelling(result)

        # 步骤3: 转换序数词（第2 → 第二）
        result = self._convert_ordinal_numbers(result)

        # 步骤4: 转换中文数字
        result = self._convert_chinese_numbers(result)

        # 步骤5: 应用 pangu 风格的空格规则（核心）
        result = self._apply_pangu_spacing(result)

        # 步骤6: 修复英文大小写
        result = self._fix_english_capitalization(result)

        logger.debug(f"规则文本后处理: '{text}' → '{result}'")
        return result

    def _remove_fillers(self, text: str) -> str:
        """去除填充词"""
        result = text

        # 删除句首填充词
        for pattern in self._sentence_initial_fillers:
            result = pattern.sub('', result)

        # 删除句尾填充词
        for pattern in self._sentence_final_fillers:
            result = pattern.sub('', result)

        # 清理多余空格
        result = re.sub(r'\s+', ' ', result)
        result = re.sub(r'^\s+|\s+$', '', result)

        return result

    def _fix_common_asr_errors(self, text: str) -> str:
        """
        修复语音识别的常见错误

        针对容易混淆的词汇进行修正
        """
        result = text

        # 常见识别错误映射（按上下文匹配）
        common_errors = [
            # GitHub 相关
            (r'\bget up\b', 'github'),  # "get up" → "github"
            (r'\bget hub\b', 'github'),  # "get hub" → "github"

            # 其他常见错误（可继续添加）
            # (r'\b错误写法\b', '正确写法'),
        ]

        for pattern, correction in common_errors:
            result = re.sub(pattern, correction, result, flags=re.IGNORECASE)

        return result

    def _fix_letter_spelling(self, text: str) -> str:
        """
        修复逐字母拼写（语音识别特有功能）

        场景：语音识别将 "API" 识别为 "a p i"
        """
        result = text

        def try_fix(match):
            letters_part = match.group(0)
            letters = letters_part.replace(' ', '')
            # 只有在字典中存在时才修复
            if letters.lower() in self._english_capitalization:
                return letters
            return match.group(0)

        result = self._letter_spacing_pattern.sub(try_fix, result)
        return result

    def _apply_pangu_spacing(self, text: str) -> str:
        """
        应用 pangu 风格的空格规则（核心逻辑）

        参考 pangu.py 的 spacing() 函数
        """
        # 如果没有 CJK 字符，直接返回
        if not ANY_CJK.search(text):
            return text

        result = text

        # 按照 pangu.py 的顺序应用规则
        result = self._cjk_ans.sub(r'\1 \2', result)      # CJK → 英文
        result = self._ans_cjk.sub(r'\1 \2', result)      # 英文 → CJK
        result = self._cjk_operator_ans.sub(r'\1 \2 \3', result)  # CJK 操作符 英文
        result = self._ans_operator_cjk.sub(r'\1 \2 \3', result)  # 英文 操作符 CJK
        result = self._cjk_left_bracket.sub(r'\1 \2', result)     # CJK 括号
        result = self._right_bracket_cjk.sub(r'\1 \2', result)    # 括号 CJK
        result = self._an_left_bracket.sub(r'\1 \2', result)       # 英文 括号
        result = self._right_bracket_an.sub(r'\1 \2', result)      # 括号 英文
        result = self._cjk_quote.sub(r'\1 \2', result)            # CJK 引号
        result = self._quote_cjk.sub(r'\1 \2', result)            # 引号 CJK

        # 清理多余空格
        result = re.sub(r'  +', ' ', result)

        # 后处理：移除阿拉伯数字和中文单位/量词之间的空格
        # 2 万 → 2万
        # 100 个 → 100个
        # 但保留合理空格：I have 2 apples（英文中间的空格保留）
        result = re.sub(r'(\d+)\s+([个万千百亿十本本书条张件台套双对只支瓶盒袋份位岁级])', r'\1\2', result)

        return result

    def _fix_english_capitalization(self, text: str) -> str:
        """修复英文大小写（v1.5.4: 单次 alternation 正则扫描）"""
        if not self._english_terms_pattern:
            return text
        terms = self._english_capitalization
        return self._english_terms_pattern.sub(
            lambda m: terms[m.group(1).lower()],
            text,
        )

    def _convert_ordinal_numbers(self, text: str) -> str:
        """
        转换序数词中的阿拉伯数字为中文数字

        处理规则：
        - 第1 → 第一
        - 第2 → 第二
        - 第10 → 第十
        - 第23 → 第二十三

        保持已是中文的序数词不变：
        - 第一 → 第一
        """
        # 中文数字映射（0-10，以及百千万亿）
        digit_map = {
            '0': '〇', '1': '一', '2': '二', '3': '三', '4': '四',
            '5': '五', '6': '六', '7': '七', '8': '八', '9': '九',
            '10': '十',
        }

        def number_to_chinese(num_str: str) -> str:
            """将数字字符串转换为中文"""
            try:
                num = int(num_str)
                if num == 0:
                    return '〇'
                elif num < 10:
                    return digit_map[num_str]
                elif num == 10:
                    return '十'
                elif num < 20:
                    return '十' + digit_map.get(num_str[1], '')
                elif num < 100:
                    tens = num // 10
                    ones = num % 10
                    result = digit_map[str(tens)] + '十'
                    if ones > 0:
                        result += digit_map[str(ones)]
                    return result
                else:
                    # 更大的数字：简单映射
                    return num_str
            except:
                return num_str

        # 匹配 "第" + 阿拉伯数字的模式
        def replace_ordinal(match):
            """替换序数词"""
            number_str = match.group(1)
            chinese_num = number_to_chinese(number_str)
            return f"第{chinese_num}"

        # 使用正则表达式查找并替换
        # 模式：第 + 可选空格 + 一个或多个数字（处理"第2"和"第 2"两种情况）
        result = re.sub(r'第\s*(\d+)', replace_ordinal, text)

        if result != text:
            logger.info(f"序数词转换: '{text}' → '{result}'")

        return result

    def _convert_chinese_numbers(self, text: str) -> str:
        """
        中文数字转阿拉伯数字 - 保守模式 (v2 重写)

        设计原则：默认不转，只转明确数字场景。
        中文里"一/二/十"的非数字用法（一下/一周/十几/二话）是开放集合，
        白名单永远堵不完。改为"白名单允许转"代替"白名单保护不转"。

        允许转换的 3 种场景：
        1. 4+ 位连续中文数字串（电话/编号/年份）：一二三四五 → 12345
        2. "幺"开头的数字串：幺三八幺二 → 13812
        3. 四位数年份："X年" 模式：二零二六年 → 2026年

        其他所有情况一律保留中文。代价：
        - "我有十三本书" 保留中文（用户期望就是中文，可接受）
        - 真要数字时用"幺三"或连续 4 位数字念法即可

        Returns:
            转换后的文本（多数情况下原样返回）
        """
        # 快速短路：没有中文数字字符直接返回
        if not any(c in text for c in '零一二三四五六七八九十两〇幺'):
            return text

        try:
            import cn2an
        except ImportError:
            logger.warning("cn2an 库未安装，跳过中文数字转换")
            return text

        try:
            result = text

            # 场景 3: 四位数年份 (二零二六年, 一九九八年)
            year_pattern = re.compile(r'([一二三四五六七八九〇零])([一二三四五六七八九〇零])([一二三四五六七八九〇零])([一二三四五六七八九〇零])(年|年代)')
            def year_replacer(m):
                digits = ''
                for ch in m.groups()[:4]:
                    digits += cn2an.cn2an(ch, 'smart').__str__() if ch != '〇' and ch != '零' else '0'
                return f"{digits}{m.group(5)}"
            result = year_pattern.sub(year_replacer, result)

            # 场景 2: "幺"开头的连续数字串（电话风格）
            # 幺三八幺二三 → 138123（"幺"在数字串中替换为"1"）
            yao_seq_pattern = re.compile(r'幺[幺一二三四五六七八九零〇]{2,}')
            def yao_seq_replacer(m):
                seq = m.group(0)
                digit_map = {'幺': '1', '一': '1', '二': '2', '三': '3', '四': '4',
                             '五': '5', '六': '6', '七': '7', '八': '8', '九': '9',
                             '零': '0', '〇': '0'}
                return ''.join(digit_map.get(c, c) for c in seq)
            result = yao_seq_pattern.sub(yao_seq_replacer, result)

            # 场景 1: 4+ 位连续中文数字串（不含十/百/千/万/亿等单位）
            # 一二三四五 → 12345  零一二三 → 0123
            # 至少 4 位才转，避免"十三""二三"被转
            digit_seq_pattern = re.compile(r'[一二三四五六七八九零〇]{4,}')
            def digit_seq_replacer(m):
                seq = m.group(0)
                digit_map = {'一': '1', '二': '2', '三': '3', '四': '4',
                             '五': '5', '六': '6', '七': '7', '八': '8', '九': '9',
                             '零': '0', '〇': '0'}
                return ''.join(digit_map.get(c, c) for c in seq)
            result = digit_seq_pattern.sub(digit_seq_replacer, result)

            return result

        except Exception as e:
            logger.warning(f"中文数字转换失败: {e}，返回原文")
            return text


# 向后兼容的别名
def process_with_rules(text: str) -> str:
    """向后兼容的处理函数"""
    processor = TextPostProcessor()
    return processor.process(text)


# ==================== 单例模式（线程安全）====================
_processor_instance: Optional[TextPostProcessor] = None
_processor_lock = None  # 延迟导入 threading


def get_text_postprocessor() -> TextPostProcessor:
    """
    获取文本后处理器单例（线程安全）

    Returns:
        TextPostProcessor: 文本后处理器实例
    """
    global _processor_instance, _processor_lock
    if _processor_lock is None:
        import threading
        _processor_lock = threading.Lock()

    if _processor_instance is None:
        with _processor_lock:
            # 双重检查锁定
            if _processor_instance is None:
                _processor_instance = TextPostProcessor()
    return _processor_instance
