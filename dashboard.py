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

    topic = {"Market": "the Indian stock market",
             "Overnight": "overnight global and Indian market news"}.get(label, label)
    lines = "\n".join(f"- {i['title']} ({i['source']}, {i['published']})" for i in items)
    prompt = f"""You are summarising news for one Indian stock market investor about {topic}.
Use ONLY these headlines. Do not invent facts or numbers.

Headlines:
{lines}

Return JSON with one key "summary": 4 to 6 sentences covering the main developments, what they
mean for the Indian market, and any risk or upcoming event mentioned. Do not give buy or sell advice."""
    try:
        text = str(call_gemini(prompt, key).get("summary", "")).strip() or "No summary returned."
        store[label] = {"sig": sig, "text": text}
        time.sleep(SUMMARY_PAUSE)
        return text
    except Exception as e:
        return f"Summary failed: {e}"


# ---------- HTML ----------
def esc(s):
    return html.escape(str(s))


def fmt_pct(p, digits=2):
    if p is None:
        return "-"
    return f"{p:+.{digits}f}%"


def fmt_num(x):
    return "-" if x is None else f"{x:,.0f}"


def fmt_x(v):
    return "-" if v is None else f"{v:.1f}x"


def fmt_frac_pct(v):
    return "-" if v is None else f"{v * 100:.1f}%"


def tone(p, invert=False):
    if p is None:
        return "flat"
    good = p >= 0
    if invert:
        good = not good
    return "up" if good else "down"


def vix_note(v):
    if v < 13:
        return "Calm (rule of thumb: below 13)"
    if v <= 18:
        return "Normal range (13 to 18)"
    return "Elevated (above 18)"


def index_card(name, price, pct, sub="", invert=False, suffix=""):
    return (f"<div class='card'><div class='label'>{esc(name)}</div>"
            f"<div class='big'>{price:,.2f}{suffix}</div>"
            f"<div class='{tone(pct, invert)}'>{fmt_pct(pct)} today</div>"
            f"<div class='sub'>{esc(sub)}</div></div>")


def yield_card(name, m):
    return (f"<div class='card'><div class='label'>{esc(name)}</div>"
            f"<div class='big'>{m['price']:.2f}%</div>"
            f"<div class='{tone(m['pct'], invert=True)}'>{fmt_pct(m['pct'])} today</div>"
            f"<div class='sub'>Rising yields can pressure equities</div></div>")


def analysis_box(title, accent, text, note):
    body = esc(text) if text else f"<span class='muted'>{esc(note)}</span>"
    return (f"<div class='box' style='--accent:{accent}'>"
            f"<h3>{esc(title)}</h3><p>{body}</p></div>")


def basket_table(rows, has_since):
    head = ["Company", "Price", "Today", "5-day", "20-day", "Trend",
            "vs Nifty (20D)", "Volume vs avg", "From 52W high"]
    if has_since:
        head.append("Since last run")
    th = "".join(f"<th>{esc(h)}</th>" for h in head)
    body = ""
    for r in rows:
        vr = "-" if r["vol_ratio"] is None else f"{r['vol_ratio']:.1f}x"
        hot = " hot" if r["vol_ratio"] and r["vol_ratio"] >= 1.5 else ""
        rs_txt = "-" if r["rs"] is None else f"{r['rs']:+.1f}%"
        trend_cls = {"Uptrend": "up", "Downtrend": "down"}.get(r["trend"], "flat")
        cells = [
            f"<td class='name'>{esc(r['name'])}</td>",
            f"<td class='num'>{r['price']:,.2f}</td>",
            f"<td class='num {tone(r['pct'])}'>{fmt_pct(r['pct'])}</td>",
            f"<td class='num {tone(r['ret5'])}'>{fmt_pct(r['ret5'], 1)}</td>",
            f"<td class='num {tone(r['ret20'])}'>{fmt_pct(r['ret20'], 1)}</td>",
            f"<td><span class='chip {trend_cls}'>{esc(r['trend'])}</span></td>",
            f"<td class='num {tone(r['rs'])}'>{rs_txt} <span class='muted'>{esc(rs_label(r['rs']))}</span></td>",
            f"<td class='num{hot}'>{vr}</td>",
            f"<td class='num'>{fmt_pct(r['from_high'], 1)}</td>",
        ]
        if has_since:
            cells.append(f"<td class='num {tone(r['since'])}'>{fmt_pct(r['since'])}</td>")
        body += "<tr>" + "".join(cells) + "</tr>"
    return f"<div class='table-wrap'><table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>"


def fundamentals_html(f):
    """The inner content shown when the Fundamentals button is pressed."""
    if f is None:
        return "<p class='muted'>Yahoo returned no fundamental data for this symbol.</p>"
    dy = "-" if f.get("div_yield") is None else f"{f['div_yield']:.2f}%"
    de = "-" if f.get("de") is None else f"{f['de']:.1f}"
    rows = [
        ("P/E (trailing)", fmt_x(f.get("pe"))),
        ("P/B", fmt_x(f.get("pb"))),
        ("Dividend yield", dy),
        ("Return on equity", fmt_frac_pct(f.get("roe"))),
        ("Debt to equity (%)", de),
        ("Profit margin", fmt_frac_pct(f.get("margin"))),
        ("Revenue growth (latest quarter, YoY)", fmt_frac_pct(f.get("rev_growth"))),
        ("Earnings growth (latest quarter, YoY)", fmt_frac_pct(f.get("eps_growth"))),
        ("Market cap band", cap_band(f.get("mcap"))),
        ("Sector", f.get("sector") or "-"),
    ]
    kv = "".join(f"<div class='kv'><span>{esc(k)}</span><b>{esc(v)}</b></div>" for k, v in rows)
    notes = "".join(f"<li>{esc(n)}</li>" for n in fund_notes(f))
    return (f"<div class='fund-grid'><div>{kv}</div>"
            f"<div><div class='label'>Plain reading</div><ul class='notes-list'>{notes}</ul>"
            f"<div class='muted'>Current values only. Yahoo does not give a free history of these "
            f"ratios, so a comparison with the stock's own past is not shown.</div></div></div>")


def catalyst_table(basket_rows, news_by_name):
    body = ""
    for r in basket_rows:
        dates = ", ".join(r["earnings"]) if r["earnings"] else "Not published"
        cat = None
        for i in news_by_name.get(r["name"], []):
            if i["category"] not in ("", "General"):
                cat = i
                break
        if cat:
            recent = (f"<span class='tag'>{esc(cat['category'])}</span>"
                      f"<a href='{esc(cat['link'])}' target='_blank'>{esc(cat['title'])}</a>")
        else:
            recent = "<span class='muted'>No recent catalyst in news</span>"
        body += (f"<tr><td class='name'>{esc(r['name'])}</td>"
                 f"<td>{esc(dates)}</td><td>{recent}</td></tr>")
    return ("<div class='table-wrap'><table><thead><tr><th>Company</th><th>Next earnings (Yahoo)</th>"
            f"<th>Latest catalyst</th></tr></thead><tbody>{body}</tbody></table></div>")


def news_block(idx, title, items, summary, fund=None):
    """A news section. If fund is given, a button swaps the news list for the fundamentals."""
    box_id = f"sec{idx}"
    if not items:
        news_view = "<p class='muted'>Nothing kept yet.</p>"
    else:
        lis = ""
        for i in items:
            tags = ""
            if i.get("new"):
                tags += "<span class='new'>NEW</span>"
            if i.get("category") and i["category"] != "General":
                tags += f"<span class='tag'>{esc(i['category'])}</span>"
            lis += (f"<li>{tags}<a href='{esc(i['link'])}' target='_blank'>{esc(i['title'])}</a>"
                    f"<div class='muted'>{esc(i['source'])} · {esc(i['published'])}</div></li>")
        news_view = f"<ul>{lis}</ul>"

    ai = (f"<details class='ai'><summary>AI summary of these articles</summary>"
          f"<p>{esc(summary)}</p></details>")

    toggle = ""
    fund_view = ""
    if fund is not None:
        toggle = (f"<button class='toggle' type='button' "
                  f"onclick=\"flip('{box_id}')\">Fundamentals</button>")
        fund_view = f"<div class='view view-fund' hidden>{fund}</div>"

    return (f"<div class='news' id='{box_id}'>"
            f"<div class='news-head'><h3>{esc(title)}</h3></div>"
            f"<div class='btnrow'>{ai}{toggle}</div>"
            f"<div class='view view-news'>{news_view}</div>"
            f"{fund_view}</div>")


CSS = """
:root { --bg:#0d0f14; --panel:#161a22; --line:#232938; --text:#d7dbe3; --muted:#8b93a1;
        --amber:#e8a33d; --up:#3ddc97; --down:#ff6b6b; --flat:#8b93a1; --teal:#5fb3c9; }
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin:0; background:var(--bg); color:var(--text);
       font-family: 'Segoe UI', system-ui, Arial, sans-serif; font-size:14px; }
.wrap { max-width:1180px; margin:0 auto; padding:28px 24px 48px; }
header { display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap;
         gap:12px; padding-bottom:18px; border-bottom:1px solid var(--line); }
.eyebrow { color:var(--amber); font-size:12px; letter-spacing:.14em; text-transform:uppercase; }
h1 { font-family: Georgia, 'Times New Roman', serif; font-weight:400; font-size:30px; margin:4px 0 0; }
.status { display:flex; align-items:center; gap:12px; }
.pill { border:1px solid var(--amber); color:var(--amber); border-radius:4px; padding:3px 10px;
        font-size:12px; letter-spacing:.08em; }
h2 { font-size:12px; letter-spacing:.14em; text-transform:uppercase; color:var(--muted);
     margin:32px 0 12px; font-weight:600; }
.grid4 { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; }
.card, .panel, .box, .news { background:var(--panel); border:1px solid var(--line); border-radius:6px; }
.card { padding:16px 18px; }
.label { font-size:12px; color:var(--muted); letter-spacing:.06em; text-transform:uppercase; }
.big { font-family: Consolas, 'Courier New', monospace; font-size:26px; margin:6px 0 2px; }
.sub { color:var(--muted); font-size:12px; margin-top:6px; }
.up { color:var(--up); } .down { color:var(--down); } .flat { color:var(--flat); }
.hot { color:var(--amber); font-weight:600; }
.panel { padding:20px 22px; display:grid; grid-template-columns: 1fr 1fr; gap:24px; }
@media (max-width:820px) { .panel { grid-template-columns:1fr; } }
.verdict { font-family: Georgia, serif; font-size:34px; margin:4px 0 8px; }
.kv { display:flex; justify-content:space-between; gap:12px; padding:7px 0; border-bottom:1px solid var(--line); }
.kv span { color:var(--muted); }
.kv b { font-family: Consolas, monospace; font-weight:600; text-align:right; }
.signals { list-style:none; padding:0; margin:8px 0 0; }
.signals li { padding:5px 0; color:var(--text); }
.signals .mk { display:inline-block; width:18px; font-family:Consolas,monospace; }
.signals .p .mk { color:var(--up); } .signals .n .mk { color:var(--down); } .signals .z .mk { color:var(--muted); }
.boxes { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; align-items:start; }
@media (max-width:900px) { .boxes { grid-template-columns:1fr; } }
.box { padding:18px 20px; border-top:2px solid var(--accent); }
.box h3 { margin:0 0 10px; font-size:14px; font-weight:600; }
.box p { margin:0; line-height:1.6; color:#c3c9d4; }
.table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:6px; background:var(--panel); }
table { width:100%; border-collapse:collapse; }
th, td { padding:10px 14px; text-align:left; border-bottom:1px solid var(--line); white-space:nowrap; }
th { color:var(--muted); font-size:12px; font-weight:500; letter-spacing:.04em; }
td.name { font-weight:600; }
.num { text-align:right; font-family: Consolas, monospace; }
.chip { font-size:12px; padding:2px 8px; border-radius:4px; border:1px solid var(--line); }
.chip.up { border-color:var(--up); } .chip.down { border-color:var(--down); }
.news { padding:16px 20px; margin-bottom:12px; }
.news-head h3 { margin:0 0 8px; font-size:14px; font-weight:600; }
.btnrow { display:flex; gap:10px; align-items:flex-start; flex-wrap:wrap; }
.btnrow details.ai { margin:6px 0 12px; flex:1 1 320px; }
.news ul { list-style:none; padding:0; margin:0; }
.news li { padding:9px 0; border-bottom:1px solid var(--line); }
.news li:last-child { border-bottom:none; }
.news a { color:#9cc8ff; text-decoration:none; }
.news a:hover { text-decoration:underline; }
details.ai summary { display:inline-block; cursor:pointer; list-style:none; font-size:12px;
                     font-weight:600; background:var(--amber); color:#1a1305; border-radius:4px; padding:6px 12px; }
details.ai summary::-webkit-details-marker { display:none; }
details.ai p { background:#11141b; border-left:2px solid var(--amber); padding:12px 14px; margin:10px 0 0;
               line-height:1.6; color:#c3c9d4; }
.toggle { font-family: inherit; font-size:12px; font-weight:600; cursor:pointer; margin-top:6px;
          background:transparent; color:var(--teal); border:1px solid var(--teal); border-radius:4px; padding:6px 12px; }
.toggle:hover { background:#17303a; }
.view-fund { padding-top:12px; }
.fund-grid { display:grid; grid-template-columns:1.3fr 1fr; gap:24px; }
@media (max-width:820px) { .fund-grid { grid-template-columns:1fr; } }
.notes-list { margin:8px 0 12px; padding-left:18px; line-height:1.7; color:#c3c9d4; }
.tag { display:inline-block; font-size:11px; color:var(--amber); border:1px solid var(--amber);
       border-radius:3px; padding:1px 6px; margin-right:8px; }
.new { display:inline-block; font-size:11px; color:var(--up); border:1px solid var(--up);
       border-radius:3px; padding:1px 6px; margin-right:8px; }
.muted { color:var(--muted); font-size:12px; }
.notes { margin-top:28px; color:var(--muted); font-size:12px; line-height:1.7; }
.track { color:var(--text); font-size:13px; margin-top:12px; }
"""

SCRIPT = """
<script>
function flip(id) {
  var box = document.getElementById(id);
  var news = box.querySelector('.view-news');
  var fund = box.querySelector('.view-fund');
  var btn = box.querySelector('.toggle');
  var showFund = fund.hidden;
  fund.hidden = !showFund;
  news.hidden = showFund;
  btn.textContent = showFund ? 'Show news' : 'Fundamentals';
}
</script>
"""


def build_html(c):
    now, phase, t = c["now"], c["phase"], c["t"]
    nifty, vix = c["nifty"], c["vix"]
    parts = [f"<html><head><meta charset='utf-8'><title>Market desk</title>"
             f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<style>{CSS}</style></head><body><div class='wrap'>"]

    parts.append(
        f"<header><div><div class='eyebrow'>Daily market desk</div>"
        f"<h1>{esc(now.strftime('%A, %d %B %Y'))}</h1></div>"
        f"<div class='status'><span class='pill'>{esc(phase.upper())}</span>"
        f"<span class='muted'>Updated {now.strftime('%H:%M')}</span></div></header>")

    # 1. Indices and VIX
    parts.append("<h2>Indices</h2><div class='grid4'>")
    for r in c["index_rows"]:
        sub = trend_label(nifty) if r["name"] == "Nifty 50" and nifty else ""
        parts.append(index_card(r["name"], r["price"], r["pct"], sub=sub))
    if vix:
        parts.append(index_card("India VIX", vix["price"], vix["pct"],
                                sub=vix_note(vix["price"]), invert=True))
    parts.append("</div>")
    if c["missing"]:
        parts.append(f"<p class='notes'>No price data for: {esc(', '.join(c['missing']))}.</p>")

    # 2. Overnight and global cues
    parts.append("<h2>Overnight and global cues</h2><div class='grid4'>")
    for name in OVERNIGHT_CUES:
        m = c["overnight"].get(name)
        if m is None:
            continue
        if name == "US 10Y yield":
            parts.append(yield_card(name, m))
        else:
            parts.append(index_card(name, m["price"], m["pct"], sub="Last close"))
    for name in GLOBAL_CUES:
        m = c["cues"].get(name)
        if m is None:
            continue
        parts.append(index_card(name, m["price"], m["pct"], sub="Last close",
                                invert=(name == "USD/INR")))
    parts.append("</div>")
    if c["overnight_missing"]:
        parts.append(f"<p class='notes'>No data yet for: {esc(', '.join(c['overnight_missing']))}.</p>")

    # 3. Market health
    label = c["label"]
    verdict_color = {"Positive": "var(--up)", "Negative": "var(--down)", "Mixed": "var(--amber)"}[label]
    structure = ""
    if nifty and nifty.get("dma20") is not None:
        structure += (f"<div class='kv'><span>Nifty 20-day average</span><b>{fmt_num(nifty['dma20'])}</b></div>"
                      f"<div class='kv'><span>Nifty 50-day average</span><b>{fmt_num(nifty['dma50'])}</b></div>")
    if c["breadth_pct"] is not None:
        structure += (f"<div class='kv'><span>Breadth (tracked large caps)</span>"
                      f"<b>{c['breadth_up']} of {c['breadth_n']} up</b></div>")
    if vix:
        structure += f"<div class='kv'><span>India VIX</span><b>{vix['price']:.2f}</b></div>"

    sig_html = ""
    for text, v in c["signals"]:
        mk = {1: "p", -1: "n", 0: "z"}[v if v in (1, -1) else 0]
        sym = {"p": "+", "n": "−", "z": "·"}[mk]
        sig_html += f"<li class='{mk}'><span class='mk'>{sym}</span>{esc(text)}</li>"

    tr = c["track"]
    track_txt = (f"Sentiment calls right: {tr['sent_hit']} of {tr['sent_total']} evaluated days. "
                 f"Stock trend calls right: {tr['call_hit']} of {tr['call_total']}. "
                 f"Small samples, so treat this as a diary, not proof.") \
        if tr["sent_total"] or tr["call_total"] else \
        "Track record starts after the first full day. Each run is saved and scored on the next run."

    parts.append("<h2>Market health</h2><div class='panel'>")
    parts.append(f"<div><div class='label'>Today's sentiment</div>"
                 f"<div class='verdict' style='color:{verdict_color}'>{esc(label)}</div>"
                 f"<div class='muted'>Score {c['score']:+d} from {len(c['signals'])} signals. "
                 f"A checklist of conditions, not a forecast.</div>"
                 f"<ul class='signals'>{sig_html}</ul></div>")
    parts.append(f"<div><div class='label'>Market structure</div>{structure}"
                 f"<div class='track'>{esc(track_txt)}</div></div>")
    parts.append("</div>")

    # 4. Briefing
    show_so_far = phase == "closed" or (phase == "open" and t >= INTRADAY_FROM)
    if phase == "pre":
        so_far_note = "The market has not opened yet. This box appears after 10:15 AM."
    elif phase == "weekend":
        so_far_note = "Market is closed today. Shown on trading days after 10:15 AM."
    elif phase == "open" and t < INTRADAY_FROM:
        so_far_note = "Available from 10:15 AM, once there is enough movement to describe."
    else:
        so_far_note = ""

    a = c["analysis"]
    parts.append("<h2>Briefing</h2><div class='boxes'>")
    parts.append(analysis_box("Where the market may move, and why", "var(--amber)",
                              a.get("outlook", ""), "Waiting for the AI summary."))
    parts.append(analysis_box("Market so far today", "var(--teal)",
                              a.get("so_far", "") if show_so_far else "",
                              so_far_note or "Waiting for the AI summary."))
    parts.append(analysis_box("What moved the market, and why", "#b48cf0",
                              a.get("why", "") if show_so_far else "",
                              "Filled once the market has moved, after 10:15 AM on a trading day."))
    parts.append("</div>")

    # 5. Basket
    parts.append("<h2>My basket</h2>")
    parts.append(basket_table(c["basket_rows"], c["has_since"]) if c["basket_rows"]
                 else "<p class='muted'>No basket data.</p>")

    # 6. Catalysts
    parts.append("<h2>Catalysts</h2>")
    parts.append(catalyst_table(c["basket_rows"], c["news_by_name"]))

    # 7. News, with Fundamentals button for each basket company
    parts.append("<h2>News, most relevant, last 7 days</h2>")
    parts.append("<p class='muted'>Ranked by source, category, how often an item appears across runs, "
                 "and recency. NEW marks items found in this run. Basket companies have a "
                 "Fundamentals button that swaps the news for valuation and health figures.</p>")
    for idx, (title, items) in enumerate(c["news_parts"]):
        fund = None
        if title in c["fundamentals"]:
            fund = fundamentals_html(c["fundamentals"][title])
        parts.append(news_block(idx, title, items, c["summaries"].get(title, ""), fund))

    parts.append("<div class='notes'>"
                 "Volume is compared with the 20-day average. During market hours today's volume is still building, "
                 "so the ratio rises through the day. Breadth uses ten large caps plus your basket, not the full Nifty 50. "
                 "VIX bands are a rough rule of thumb. Overnight cues are last closes, and GIFT Nifty is not included "
                 "because its free feed is unreliable. Fundamentals come from Yahoo Finance and can be stale or "
                 "missing. Nothing here is buy or sell advice."
                 "</div>")
    parts.append(SCRIPT)
    parts.append("</div></body></html>")
    return "".join(parts)


# ---------- MAIN ----------
def main():
    now = datetime.now()
    now_ts = time.time()
    today = now.strftime("%Y-%m-%d")
    phase = market_phase(now)
    t = now.hour * 60 + now.minute

    memory = load_memory()
    last_prices = memory.get("last_prices", {})
    kept_store = memory.get("kept", {})
    summary_store = memory.get("summaries", {})
    journal = memory.get("journal", [])
    new_prices = {}
    missing = []
    cache = {}

    def metrics(symbol):
        if symbol not in cache:
            cache[symbol] = stock_metrics(symbol)
        return cache[symbol]

    print("=" * 60)
    print(f"{phase.upper()} REPORT - {now.strftime('%d %b %Y, %H:%M')}")
    print("=" * 60)

    # Indices and VIX
    nifty = metrics("^NSEI")
    index_rows = []
    print("\nINDICES")
    for name, sym in INDICES.items():
        m = metrics(sym)
        if m is None:
            print(f"  {name:<14} no data")
            missing.append(name)
            continue
        new_prices[sym] = m["price"]
        index_rows.append({"name": name, "price": m["price"], "pct": m["pct"]})
        print(f"  {name:<14} {m['price']:>12,.2f}   {m['pct']:+.2f}% today")
    vix = metrics(VIX_SYMBOL)
    if vix:
        print(f"  {'India VIX':<14} {vix['price']:>12,.2f}   {vix['pct']:+.2f}% today")

    # Overnight and global cues
    print("\nOVERNIGHT AND GLOBAL CUES")
    overnight = {}
    overnight_missing = []
    for name, sym in OVERNIGHT_CUES.items():
        m = metrics(sym)
        overnight[name] = m
        if m is None:
            overnight_missing.append(name)
            print(f"  {name:<20} no data")
        else:
            print(f"  {name:<20} {m['price']:>12,.2f}   {m['pct']:+.2f}%")
    cues = dict(overnight)
    for name, sym in GLOBAL_CUES.items():
        cues[name] = metrics(sym)
        if cues[name] is None:
            print(f"  {name:<20} no data")
        else:
            print(f"  {name:<20} {cues[name]['price']:>12,.2f}   {cues[name]['pct']:+.2f}%")

    # Breadth
    breadth_moves = {}
    for name, sym in BREADTH_STOCKS.items():
        m = metrics(sym)
        if m and m["pct"] is not None:
            breadth_moves[name] = m["pct"]
    breadth_up = sum(1 for v in breadth_moves.values() if v > 0)
    breadth_n = len(breadth_moves)
    breadth_pct = breadth_up / breadth_n * 100 if breadth_n else None

    # Market health
    label, score, signals = sentiment_signals(nifty, vix, breadth_pct, cues)
    print(f"\nSENTIMENT: {label} (score {score:+d})")

    # Basket
    basket_rows = []
    has_since = False
    print("\nMY BASKET")
    for name, sym in BASKET.items():
        m = metrics(sym)
        if m is None:
            print(f"  {name:<14} no data")
            missing.append(name)
            continue
        new_prices[sym] = m["price"]
        since = None
        if sym in last_prices:
            since = (m["price"] - last_prices[sym]) / last_prices[sym] * 100
            has_since = True
        rs = relative_strength(m, nifty)
        basket_rows.append({
            **m, "name": name, "symbol": sym, "since": since,
            "trend": trend_label(m), "rs": rs, "rs_label": rs_label(rs),
            "earnings": earnings_dates(sym),
        })
        print(f"  {name:<14} {m['price']:>12,.2f}   {m['pct']:+.2f}% today   {trend_label(m)}")

    # Fundamentals for the basket
    print("\nFUNDAMENTALS")
    fund_data = {}
    for name, sym in BASKET.items():
        f = fundamentals(sym)
        fund_data[name] = f
        print(f"  {name:<14} {'ok' if f else 'no data'}")

    # News
    context_titles = []
    market_pool = {}
    for i in fetch_news(MARKET_NEWS_QUERY, 10):
        context_titles.append(i["title"])
        add_candidate(market_pool, i, "General")
    for q in MACRO_QUERIES:
        for i in fetch_news(q, 5):
            context_titles.append(i["title"])
            add_candidate(market_pool, i, "General")
    news_parts = [("Market", merge_into_store(kept_store, "Market", market_pool, now_ts, KEEP_MARKET))]

    overnight_pool = {}
    for q in OVERNIGHT_NEWS_QUERIES:
        for i in fetch_news(q, 5):
            context_titles.append(i["title"])
            add_candidate(overnight_pool, i, "General")
    news_parts.append(("Overnight", merge_into_store(kept_store, "Overnight", overnight_pool,
                                                     now_ts, KEEP_OVERNIGHT)))

    for name in BASKET:
        pool = {}
        for label_c, terms in CATEGORY_QUERIES.items():
            for i in fetch_news(f"{name} {terms} India", NEWS_PER_QUERY):
                context_titles.append(i["title"])
                if matches_category(i["title"], label_c):
                    add_candidate(pool, i, label_c)
        for i in fetch_news(f"{name} share India", NEWS_PER_COMPANY):
            context_titles.append(i["title"])
            add_candidate(pool, i, "General")
        news_parts.append((name, merge_into_store(kept_store, name, pool, now_ts, KEEP_PER_COMPANY)))

    new_count = sum(1 for _, items in news_parts for i in items if i.get("new"))
    kept_count = sum(len(items) for _, items in news_parts)
    print(f"\nNEWS: {new_count} new, {kept_count} kept in total")
    news_by_name = {title: items for title, items in news_parts}

    # Journal
    nifty_price = nifty["price"] if nifty else None
    entry = {
        "date": today, "time": now.strftime("%H:%M"),
        "sentiment": label, "score": score,
        "nifty": nifty_price,
        "prices": {r["name"]: r["price"] for r in basket_rows},
        "calls": {r["name"]: r["trend"] for r in basket_rows},
    }
    update_journal(journal, today, entry)
    evaluate_journal(journal, today, nifty_price, {r["name"]: r["price"] for r in basket_rows})
    track = track_record(journal)

    # Written briefing
    headlines = list(dict.fromkeys(context_titles))[:40]
    snapshot_lines = [f"Sentiment: {label} (score {score:+d})"]
    snapshot_lines += [f"- {t_}" for t_, _ in signals]
    for name, m in overnight.items():
        if m:
            snapshot_lines.append(f"{name}: {m['price']:,.2f}, {fmt_pct(m['pct'])} last session")
    for r in basket_rows:
        rs_txt = "n/a" if r["rs"] is None else format(r["rs"], "+.1f") + "% vs Nifty over 20 days"
        vr_txt = "n/a" if r["vol_ratio"] is None else format(r["vol_ratio"], ".1f") + "x average volume"
        snapshot_lines.append(f"{r['name']}: {r['trend']}, today {fmt_pct(r['pct'])}, {rs_txt}, {vr_txt}")
    snapshot = "\n".join(snapshot_lines)

    analysis, err = get_briefing(build_prompt(phase, snapshot, headlines))
    if analysis is None:
        analysis = {"outlook": f"{err} Top headlines: " + "; ".join(headlines[:5]),
                    "so_far": "", "why": ""}
    print("Briefing: " + (err or "ok"))

    # Section summaries
    print("Section summaries:")
    summaries = {}
    for title, items in news_parts:
        summaries[title] = section_summary(title, items, summary_store)
        print(f"  {title:<24} done")

    # Save memory
    memory["last_prices"] = {**last_prices, **new_prices}
    memory["kept"] = kept_store
    memory["summaries"] = summary_store
    memory["journal"] = journal
    memory["last_run"] = now.strftime("%Y-%m-%d %H:%M")
    memory.pop("seen_links", None)
    save_memory(memory)

    # Render page
    page = build_html({
        "now": now, "phase": phase, "t": t,
        "index_rows": index_rows, "vix": vix, "nifty": nifty,
        "overnight": overnight, "overnight_missing": overnight_missing,
        "cues": cues, "breadth_pct": breadth_pct,
        "breadth_up": breadth_up, "breadth_n": breadth_n,
        "label": label, "score": score, "signals": signals,
        "track": track, "basket_rows": basket_rows, "has_since": has_since,
        "fundamentals": fund_data,
        "news_parts": news_parts, "news_by_name": news_by_name,
        "missing": missing, "analysis": analysis, "summaries": summaries,
    })
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(page)
    webbrowser.open("file://" + os.path.abspath(REPORT_FILE))
    print(f"\nReport saved as {REPORT_FILE} and opened in your browser.")


if __name__ == "__main__":
    print("Starting dashboard...")
    main()
