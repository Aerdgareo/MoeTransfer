"""
互相传输应用的配置
"""

from backend import APP_ROOT

# 应用配置
APP_NAME = "MoeTransfer"
APP_VERSION = "1.1.4"

# 本机 HTTP 服务端口。不要用 8787：Windows 上它可能落在系统保留端口段
# （如 Hyper-V/WSL 保留的 8714-8813），bind() 会抛 WinError 10013，且往后试的
# 几个端口同样在保留段内。统一放这里，避免 sender / 前端各写一份漂移。
DEFAULT_HTTP_PORT = 18887

# 项目与作者信息。检查更新要拿它拼 API 地址，界面上也要显示，统一放这里
PROJECT_URL = "https://github.com/Aerdgareo/MoeTransfer"
AUTHOR_NAME = "Aerdgareo"
AUTHOR_URL = "https://github.com/Aerdgareo"
APP_WIDTH = 1000
APP_HEIGHT = 700
APP_MIN_WIDTH = 800
APP_MIN_HEIGHT = 600

# 前端配置
FRONTEND_DIR = "frontend"
INDEX_FILE = "index.html"

DEFAULT_CATEGORY_COLOR = "#007bff"

# 优先级配置
PRIORITY_LEVELS = {
    "high": {"label": "高", "color": "#dc3545", "icon": "🔴"},
    "medium": {"label": "中", "color": "#ffc107", "icon": "🟡"},
    "low": {"label": "低", "color": "#28a745", "icon": "🟢"},
    "none": {"label": "无", "color": "#6c757d", "icon": "⚪"}
}

# 数据文件配置
DEFAULT_DATA_FILE = "data/todo.db"

def get_default_data_file() -> str:
    """获取默认数据文件路径"""
    return str(APP_ROOT / DEFAULT_DATA_FILE)