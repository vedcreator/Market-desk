import calendar
import html
import json
import os
import time
import webbrowser
from datetime import datetime
from urllib.parse import quote_plus

import feedparser
import requests
import yfinance as yf

# ---------- SETTINGS ----------
INDICES = {"Nifty 50": "^NSEI", "Sensex": "^BSESN", "Bank Nifty": "^NSEBANK"}
VIX_SYMBOL = "^INDIAVIX"

BASKET = {
    "GMM Pfaudler": "GMMPFAUDLR.NS",
    "CG Power": "CGPOWER.NS",
    "RVNL": "RVNL.NS",
    "IRFC": "IRFC.NS",
    "Texmaco Rail": "TEXRAIL.NS",
    "Titagarh Rail": "TITAGARH.NS",
}

# Large caps used only for market breadth (how many are up today).
BREADTH_STOCKS = {
    "Reliance": "RELIANCE.NS", "HDFC Bank": "HDFCBANK.NS", "ICICI Bank": "ICICIBANK.NS",
    "Infosys": "INFY.NS", "TCS": "TCS.NS", "ITC": "ITC.NS", "SBI": "SBIN.NS",
    "Bharti Airtel": "BHARTIARTL.NS", "L&T": "LT.NS", "Axis Bank": "AXISBANK.NS",
}

# Overnight cues: US close, Asian open, US 10-year yield (Yahoo gives it in percent).
OVERNIGHT_CUES = {
    "Dow Jones": "^DJI",
    "S&P 500": "^GSPC",
    "Nasdaq": "^IXIC",
    "Nikkei 225": "^N225",
    "Hang Seng": "^HSI",
    "Kospi": "^KS11",
    "Shanghai Composite": "000001.SS",
    "US 10Y yield": "^TNX",
}

# Other global cues, pulled as prices (last close).
GLOBAL_CUES = {
    "Brent crude": "BZ=F",
    "USD/INR": "INR=X",
}

OVERNIGHT_NEWS_QUERIES = [
    "US stock market overnight Dow Nasdaq",
    "Asian stock markets Nikkei Hang Seng Kospi today",
    "US Treasury yields Fed overnight",
    "India companies announcements overnight results today",
]

CATEGORY_QUERIES = {
    "Results / board meeting": "results OR quarterly OR dividend OR \"board meeting\"",
    "Orders / contracts": "\"order win\" OR \"bags order\" OR contract OR awarded",
    "Regulatory / ratings": "\"credit rating\" OR SEBI OR penalty OR \"show cause\"",
}

CATEGORY_KEYWORDS = {
    "Results / board meeting": ["result", "quarter", "q1", "q2", "q3", "q4",
                                "dividend", "board meeting", "profit", "revenue"],
    "Orders / contracts": ["order", "contract", "bags", "wins", "awarded", "procure"],
    "Regulatory / ratings": ["rating", "sebi", "penalty", "fine", "show cause",
                             "downgrade", "upgrade", "crisil", "icra", "care ratings", "fitch"],
}

TRUSTED_SOURCES = ["economic times", "business standard", "moneycontrol", "livemint",
                   "mint", "reuters", "ndtv", "times of india", "cnbc", "business line",
                   "financial express", "the hindu", "upstox", "hindustan times",
                   "business upturn", "kalkine", "equitymaster", "trade brains",
                   "scanx", "et infra"]

# Gemini key. On GitHub the key comes from a secret (see the workflow file),
# so leave this empty there. On your PC you can use gemini_key.txt instead.
GEMINI_KEY_FILE = "gemini_key.txt"
GEMINI_API_KEY = ""
FALLBACK_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]
EXCLUDE_MODEL_WORDS = ["tts", "image", "embedding", "live", "audio", "aqa",
                       "computer-use", "robotics", "learnlm", "imagen", "veo"]

MARKET_NEWS_QUERY = "Indian stock market Nifty Sensex GIFT Nifty"
MACRO_QUERIES = [
    "global markets oil crude US Fed geopolitics today",
    "India economy policy RBI government news today",
]
MAX_AGE_DAYS = 7
NEWS_PER_QUERY = 5
NEWS_PER_COMPANY = 4
KEEP_PER_COMPANY = 8
KEEP_MARKET = 10
KEEP_OVERNIGHT = 6
INTRADAY_FROM = 10 * 60 + 15
SUMMARY_PAUSE = 4
JOURNAL_DAYS = 90
MEMORY_FILE = "memory.json"
REPORT_FILE = "report.html"

_MODEL_CACHE = {}


def get_gemini_key():
    if os.path.exists(GEMINI_KEY_FILE):
