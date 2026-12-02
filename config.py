import os

# ================= 1. 运行模式控制 =================
REPORT_MODE = os.environ.get("REPORT_MODE", "DAILY").strip().upper()
if REPORT_MODE not in {"DAILY", "WEEKLY", "MONTHLY"}:
    REPORT_MODE = "DAILY"

MODE_CONFIG = {
    "DAILY": {
        "time_range": "2d",          # Google RSS 留重叠窗口，配合历史库去重防漏抓
        "lookback_hours": 36,        # Direct RSS 多回溯 12 小时，对冲调度与收录延迟
        "history_days": 7,           # 跨天去重参考最近 7 天历史
        "max_fulltext_fetch": 60,    # 预筛选后最多发起全文抓取篇数
        "ai_sample_limit": 45,       # 精选高相关文章送入 AI
        "title_prefix": "【电信日报】",
        "type_en": "DAILY REPORT",
    },
    "WEEKLY": {
        "time_range": "7d",
        "lookback_hours": 24 * 7,
        "history_days": 7,           # 周报优先直接聚合近 7 天本地 history 存档
        "max_fulltext_fetch": 80,
        "ai_sample_limit": 70,
        "title_prefix": "【电信周报】",
        "type_en": "WEEKLY REPORT",
    },
    "MONTHLY": {
        "time_range": "30d",
        "lookback_hours": 24 * 30,
        "history_days": 30,          # 月报优先直接聚合近 30 天本地 history 存档
        "max_fulltext_fetch": 100,
        "ai_sample_limit": 90,
        "title_prefix": "【电信月报】",
        "type_en": "MONTHLY REPORT",
    },
}

CURRENT_CFG = MODE_CONFIG[REPORT_MODE]
TIME_RANGE = CURRENT_CFG["time_range"]
LOOKBACK_HOURS = CURRENT_CFG["lookback_hours"]
HISTORY_DAYS = CURRENT_CFG["history_days"]
MAX_FULLTEXT_FETCH = CURRENT_CFG["max_fulltext_fetch"]
AI_SAMPLE_LIMIT = CURRENT_CFG["ai_sample_limit"]
REPORT_TITLE_PREFIX = CURRENT_CFG["title_prefix"]
REPORT_TYPE_EN = CURRENT_CFG["type_en"]

# ================= 2. 爬虫调优参数 =================
SCRAPE_WORKERS = int(os.environ.get("SCRAPE_WORKERS", "6"))
REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT", "12"))
MAX_CONTENT_CHARS = int(os.environ.get("MAX_CONTENT_CHARS", "1500"))
MIN_VALID_CONTENT_CHARS = int(os.environ.get("MIN_VALID_CONTENT_CHARS", "200"))
MIN_RELEVANCE_SCORE = int(os.environ.get("MIN_RELEVANCE_SCORE", "1"))
JINA_FALLBACK_LIMIT = int(os.environ.get("JINA_FALLBACK_LIMIT", "12"))

# ================= 3. API 与 邮箱配置 =================
LLM_API_KEY = os.environ.get("LLM_API_KEY")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com")
# DeepSeek 已下线 deepseek-chat，默认使用 deepseek-flash（支持通过环境变量覆盖）
LLM_MODEL = os.environ.get("LLM_MODEL", "deepseek-flash")

SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SENDER_EMAIL = os.environ.get("SENDER_EMAIL")
SENDER_PASSWORD = os.environ.get("SENDER_PASSWORD")
# 请在 GitHub Secrets 中配置 RECEIVER_EMAIL，避免公开仓库暴露个人邮箱
RECEIVER_EMAIL = os.environ.get("RECEIVER_EMAIL", "")

# ================= 4. 路径配置 =================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
HISTORY_DIR = os.path.join(DATA_DIR, "history")
RAW_NEWS_FILE = os.path.join(DATA_DIR, "raw_news.json")
REPORT_FILE = os.path.join(DATA_DIR, "report.html")

os.makedirs(HISTORY_DIR, exist_ok=True)
