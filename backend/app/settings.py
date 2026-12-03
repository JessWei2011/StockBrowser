import os
from pathlib import Path
from dotenv import load_dotenv

# 載入專案根目錄的 .env
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")

class Settings:
    SJ_API_KEY: str = os.getenv("SJ_API_KEY", "")
    SJ_SECRET_KEY: str = os.getenv("SJ_SECRET_KEY", "")
    SJ_CA_PATH: str = os.getenv("SJ_CA_PATH", "")
    SJ_CA_PASSWD: str = os.getenv("SJ_CA_PASSWD", "")
    SJ_PERSON_ID: str = os.getenv("SJ_PERSON_ID", "")
    SJ_SIMULATION: bool = os.getenv("SJ_SIMULATION", "false").lower() in ("true", "1", "t")
    
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))
    
    DB_PATH: Path = BASE_DIR / os.getenv("DB_PATH", "data/stock_browser.db")
    CACHE_DB_PATH: Path = BASE_DIR / os.getenv("CACHE_DB_PATH", "data/stock_cache.db")
    KLINE_DB_PATH: Path = BASE_DIR / os.getenv("KLINE_DB_PATH", "data/kline_history.db")
    USE_KLINE_DB_PIPELINE: bool = os.getenv("USE_KLINE_DB_PIPELINE", "false").lower() in ("true", "1", "t")
    
    # 支援在收盤或週末期間微幅模擬跳動，方便測試 1Hz 推播及 UI 渲染
    ENABLE_OFFHOURS_MOCK_TICKS: bool = os.getenv("ENABLE_OFFHOURS_MOCK_TICKS", "true").lower() in ("true", "1", "t")

    # Gemini API Key (用於生成個股 AI 產業筆記：業務/客戶/AI交會點)
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

    def __init__(self):
        if not self.GEMINI_API_KEY:
            # 優先嘗試從同層級 StockCenter/.env 讀取共用金鑰
            stockcenter_env = BASE_DIR.parent / "StockCenter" / ".env"
            if stockcenter_env.exists():
                try:
                    with open(stockcenter_env, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line.startswith("GEMINI_API_KEY="):
                                self.GEMINI_API_KEY = line.split("=", 1)[1].strip()
                                break
                except Exception:
                    pass

settings = Settings()
