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
        with open(GEMINI_KEY_FILE, "r", encoding="utf-8") as f:
            key = f.read().strip()
            if key:
                return key
    return GEMINI_API_KEY.strip()


# ---------- MARKET DATA ----------
def pct_change(close, n):
    if len(close) <= n:
        return None
    return float((close.iloc[-1] / close.iloc[-1 - n] - 1) * 100)


def stock_metrics(symbol):
    """Price, moves, averages, volume ratio and 52-week position for one symbol."""
    try:
        h = yf.Ticker(symbol).history(period="1y")
    except Exception:
        return None
    if h is None or h.empty or "Close" not in h:
        return None
    h = h.dropna(subset=["Close"])
    if len(h) < 2:
        return None

    close = h["Close"]
    last = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    m = {
        "price": last,
        "pct": (last - prev) / prev * 100,
        "dma20": float(close.tail(20).mean()) if len(close) >= 20 else None,
        "dma50": float(close.tail(50).mean()) if len(close) >= 50 else None,
        "ret5": pct_change(close, 5),
        "ret20": pct_change(close, 20),
        "vol_ratio": None,
    }
    if "Volume" in h and len(h) >= 21:
        avg = float(h["Volume"].iloc[-21:-1].mean())
        if avg > 0:
            m["vol_ratio"] = float(h["Volume"].iloc[-1]) / avg
    hi = float(close.tail(252).max())
    lo = float(close.tail(252).min())
    m["from_high"] = (last - hi) / hi * 100
    m["from_low"] = (last - lo) / lo * 100
    return m


def trend_label(m):
    if not m or m.get("dma20") is None or m.get("dma50") is None:
        return "Not enough data"
    p = m["price"]
    if p > m["dma20"] and p > m["dma50"]:
        return "Uptrend"
    if p < m["dma20"] and p < m["dma50"]:
        return "Downtrend"
    return "Mixed"


def relative_strength(m, nifty):
    """Stock's 20-day return minus Nifty's 20-day return."""
    if not m or not nifty or m.get("ret20") is None or nifty.get("ret20") is None:
        return None
    return m["ret20"] - nifty["ret20"]


def rs_label(rs):
    if rs is None:
        return ""
    if rs > 2:
        return "Outperforming"
    if rs < -2:
        return "Lagging"
    return "In line"


def earnings_dates(symbol):
    """Next earnings date from Yahoo, if it publishes one. Often missing for NSE names."""
    try:
        cal = yf.Ticker(symbol).calendar
    except Exception:
        return []
    if isinstance(cal, dict):
        ed = cal.get("Earnings Date")
        if isinstance(ed, (list, tuple)):
            return [str(d)[:10] for d in ed]
        if ed:
            return [str(ed)[:10]]
    return []


# ---------- FUNDAMENTALS ----------
def fundamentals(symbol):
    """Company health figures from Yahoo. Returns None if Yahoo gives nothing usable."""
    try:
        info = yf.Ticker(symbol).info or {}
    except Exception:
        return None
    keys = ["trailingPE", "priceToBook", "dividendYield", "returnOnEquity", "debtToEquity",
            "profitMargins", "revenueGrowth", "earningsGrowth", "marketCap", "sector"]
    if not any(info.get(k) is not None for k in keys):
        return None
    return {
        "pe": info.get("trailingPE"),
        "pb": info.get("priceToBook"),
        "div_yield": info.get("dividendYield"),
        "roe": info.get("returnOnEquity"),
        "de": info.get("debtToEquity"),
        "margin": info.get("profitMargins"),
        "rev_growth": info.get("revenueGrowth"),
        "eps_growth": info.get("earningsGrowth"),
        "mcap": info.get("marketCap"),
        "sector": info.get("sector"),
    }


def cap_band(mcap):
    """Approximate Indian cap bands in crore rupees (1 crore = 10 million). SEBI ranks by size,
    so these thresholds are a rough rule of thumb."""
    if not mcap:
        return "Not available"
    crore = mcap / 1e7
    if crore >= 100000:
        return "Large cap (roughly above ₹1 lakh crore)"
    if crore >= 30000:
        return "Mid cap (roughly ₹30,000 to ₹1 lakh crore)"
    return "Small cap (roughly below ₹30,000 crore)"


def fund_notes(f):
    """Plain-language readings. Descriptions, not buy or sell calls."""
    notes = []
    if f.get("pe") is not None:
        if f["pe"] > 50:
            notes.append("Priced richly on earnings (P/E above 50)")
        elif f["pe"] < 15:
            notes.append("Low P/E, cheap on earnings or the market doubts the profits")
    if f.get("roe") is not None:
        if f["roe"] >= 0.15:
            notes.append("Strong return on equity (15% or more)")
        elif f["roe"] < 0.05:
            notes.append("Weak return on equity (below 5%)")
    if f.get("de") is not None:
        if f["de"] > 100:
            notes.append("High debt, debt above equity")
        elif f["de"] < 30:
            notes.append("Low debt")
    if f.get("rev_growth") is not None:
        notes.append(("Revenue growing" if f["rev_growth"] > 0 else "Revenue shrinking")
                     + f" ({f['rev_growth'] * 100:+.1f}% latest quarter, year on year)")
    if f.get("eps_growth") is not None:
        notes.append(("Earnings growing" if f["eps_growth"] > 0 else "Earnings falling")
                     + f" ({f['eps_growth'] * 100:+.1f}% latest quarter, year on year)")
    return notes or ["Not enough data for notes"]


def market_phase(now):
    if now.weekday() >= 5:
        return "weekend"
    t = now.hour * 60 + now.minute
    if t < 9 * 60 + 15:
        return "pre"
    if t < 15 * 60 + 30:
        return "open"
    return "closed"


# ---------- MARKET HEALTH ----------
def sentiment_signals(nifty, vix, breadth_pct, cues):
    """Simple, visible rules. Each signal adds +1, -1 or 0. The total gives the label."""
    sig = []
    if nifty and nifty.get("dma20") is not None:
        above = nifty["price"] > nifty["dma20"]
        sig.append(("Nifty above its 20-day average" if above
                    else "Nifty below its 20-day average", 1 if above else -1))
    if nifty and nifty.get("dma50") is not None:
        above = nifty["price"] > nifty["dma50"]
        sig.append(("Nifty above its 50-day average" if above
                    else "Nifty below its 50-day average", 1 if above else -1))
    if breadth_pct is not None:
        if breadth_pct >= 60:
            sig.append((f"Breadth strong: {breadth_pct:.0f}% of tracked stocks up", 1))
        elif breadth_pct <= 40:
            sig.append((f"Breadth weak: {breadth_pct:.0f}% of tracked stocks up", -1))
        else:
            sig.append((f"Breadth mixed: {breadth_pct:.0f}% of tracked stocks up", 0))
    if vix and vix.get("pct") is not None:
        if vix["pct"] < 0:
            sig.append(("India VIX falling, less fear in the market", 1))
        else:
            sig.append(("India VIX rising, more fear in the market", -1))
    us = cues.get("S&P 500")
    if us and us.get("pct") is not None:
        sig.append((f"S&P 500 {us['pct']:+.2f}% in the last US session", 1 if us["pct"] > 0 else -1))
    crude = cues.get("Brent crude")
    if crude and crude.get("pct") is not None:
        if crude["pct"] > 1:
            sig.append(("Brent crude up more than 1%, a headwind for India", -1))
        elif crude["pct"] < -1:
            sig.append(("Brent crude down more than 1%, a tailwind for India", 1))
    rupee = cues.get("USD/INR")
    if rupee and rupee.get("pct") is not None:
        if rupee["pct"] > 0.3:
            sig.append(("Rupee weakening against the dollar", -1))
        elif rupee["pct"] < -0.3:
            sig.append(("Rupee strengthening against the dollar", 1))

    score = sum(v for _, v in sig)
    label = "Positive" if score >= 3 else "Negative" if score <= -3 else "Mixed"
    return label, score, sig


# ---------- JOURNAL (accuracy tracking) ----------
def update_journal(journal, today, entry):
    if journal and journal[-1]["date"] == today:
        journal[-1] = entry
    else:
        journal.append(entry)
    del journal[:-JOURNAL_DAYS]


def evaluate_journal(journal, today, nifty_price, prices_now):
    """Score past days against today's prices. Only past days are scored."""
    for e in journal:
        if e["date"] == today or "result" in e:
            continue
        if nifty_price and e.get("nifty"):
            move = nifty_price - e["nifty"]
            if e["sentiment"] == "Mixed":
                e["result"] = "neutral"
            else:
                right = move > 0 if e["sentiment"] == "Positive" else move < 0
                e["result"] = "hit" if right else "miss"
        e["call_results"] = {}
        for name, trend in e.get("calls", {}).items():
            old = e.get("prices", {}).get(name)
            now_p = prices_now.get(name)
            if not old or not now_p:
                e["call_results"][name] = "neutral"
            elif trend == "Uptrend":
                e["call_results"][name] = "hit" if now_p > old else "miss"
            elif trend == "Downtrend":
                e["call_results"][name] = "hit" if now_p < old else "miss"
            else:
                e["call_results"][name] = "neutral"


def track_record(journal, last=20):
    recent = journal[-last:]
    s_done = [e for e in recent if e.get("result") in ("hit", "miss")]
    s_hit = sum(1 for e in s_done if e["result"] == "hit")
    c_hit = c_tot = 0
    for e in recent:
        for r in e.get("call_results", {}).values():
            if r in ("hit", "miss"):
                c_tot += 1
                c_hit += r == "hit"
    return {"sent_hit": s_hit, "sent_total": len(s_done), "call_hit": c_hit, "call_total": c_tot}


# ---------- MEMORY, FETCHING AND RANKING ----------
def load_memory():
    if os.path.exists(MEMORY_FILE):
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_memory(data):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def fetch_news(query, limit):
    url = ("https://news.google.com/rss/search?q=" + quote_plus(query)
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    feed = feedparser.parse(url)
    cutoff = time.time() - MAX_AGE_DAYS * 86400
    items = []
    for entry in feed.entries:
        pp = entry.get("published_parsed")
        ts = calendar.timegm(pp) if pp else time.time()
        if ts < cutoff:
            continue
        source = entry.get("source", {})
        items.append({
            "title": entry.get("title", ""),
            "link": entry.get("link", ""),
            "published": entry.get("published", ""),
            "source": source.get("title", "Unknown source"),
            "ts": ts,
            "category": "",
        })
        if len(items) >= limit:
            break
    return items


def matches_category(title, label):
    text = title.lower()
    return any(word in text for word in CATEGORY_KEYWORDS[label])


def add_candidate(pool, item, category):
    link = item["link"]
    if link not in pool:
        item["category"] = category
        item["hits"] = 0
        pool[link] = item
    c = pool[link]
    c["hits"] += 1
    if c["category"] == "General" and category != "General":
        c["category"] = category


def relevance(item, cutoff, now_ts):
    src = item.get("source", "").lower()
    trusted = 2 if any(t in src for t in TRUSTED_SOURCES) else 0
    category = 1 if item.get("category") not in ("", "General") else 0
    persistence = min(item.get("runs", 1), 5)
    recency = max(0.0, min(1.0, (item["ts"] - cutoff) / (MAX_AGE_DAYS * 86400)))
    return trusted + category + persistence + 3 * recency + item.get("hits", 0)


def merge_into_store(store, key, pool, now_ts, keep):
    kept = store.get(key, {})
    cutoff = now_ts - MAX_AGE_DAYS * 86400

    for v in kept.values():
        v["new"] = False
        v["hits"] = 0

    for link, c in pool.items():
        if link in kept:
            k = kept[link]
            k["runs"] = k.get("runs", 1) + 1
            k["hits"] = c["hits"]
            if k.get("category") == "General" and c["category"] != "General":
                k["category"] = c["category"]
        else:
            c["runs"] = 1
            c["new"] = True
            kept[link] = c

    kept = {l: v for l, v in kept.items() if v["ts"] >= cutoff}
    for v in kept.values():
        v["score"] = relevance(v, cutoff, now_ts)

    ranked = sorted(kept.values(), key=lambda v: v["score"], reverse=True)[:keep]
    store[key] = {v["link"]: v for v in ranked}
    return ranked


# ---------- AI CALLS ----------
def list_models(headers):
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers=headers, timeout=30)
    r.raise_for_status()
    names = []
    for m in r.json().get("models", []):
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        name = m["name"].split("/")[-1]
        if any(w in name for w in EXCLUDE_MODEL_WORDS):
            continue
        names.append(name)
    preferred = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash", "flash", "pro"]

    def rank(n):
        for i, p in enumerate(preferred):
            if p in n:
                return i
        return len(preferred)

    return sorted(names, key=rank)


def call_gemini(prompt, key):
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    if "models" not in _MODEL_CACHE:
        try:
            _MODEL_CACHE["models"] = list_models(headers)
        except Exception:
            _MODEL_CACHE["models"] = list(FALLBACK_MODELS)

    errors = []
    for model in _MODEL_CACHE["models"][:4]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r = requests.post(url, headers=headers, json=body, timeout=60)
            r.raise_for_status()
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else "?"
            errors.append(f"HTTP {status} for {model}")
        except Exception as e:
            errors.append(f"{type(e).__name__} for {model}")
    raise RuntimeError("; ".join(errors) or "no model available")


def build_prompt(phase, snapshot, headlines):
    heads = "\n".join(f"- {h}" for h in headlines) or "- none"
    return f"""You are a sharp Indian stock market analyst writing a briefing for one investor.
Times are Indian time (IST). Current phase: {phase} (pre = before open, open = market running, closed = after close, weekend).

Market snapshot (computed from price data, use it as the main evidence):
{snapshot}

Recent headlines (use these as supporting evidence):
{heads}

Return JSON with exactly these keys. Each value is a short paragraph of 3 to 5 sentences.

"outlook": Where the market may move next and what the market seems to expect. Start from the snapshot, including the overnight US and Asian moves, then name the 2 or 3 news items or global cues behind the view. Say what would change the view. Always fill this key.

"so_far": Only if phase is open or closed, otherwise "". How the market has moved today, using the index and basket data, and the main news driving it.

"why": Only if phase is open or closed, otherwise "". The single biggest news item or the main consensus behind today's move.

Rules: Make clear that the outlook is a prediction, using words like "likely" or "may". Only quote numbers that appear in the snapshot or headlines. Do not give personal buy or sell advice."""


def get_briefing(prompt):
    key = get_gemini_key()
    if not key:
        return None, "Add your free Gemini key to gemini_key.txt on the Desktop to get written summaries."
    try:
        return call_gemini(prompt, key), None
    except Exception as e:
        return None, f"AI summary failed: {e}."


def section_summary(label, items, store):
    if not items:
        return "Nothing kept for this section yet."
    sig = "|".join(sorted(i["link"] for i in items))
    cached = store.get(label)
    if cached and cached.get("sig") == sig:
        return cached["text"]

    key = get_gemini_key()
    if not key:
        return "Add your free Gemini key to gemini_key.txt to see AI summaries."

 