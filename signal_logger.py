"""
TSLA Bot — Logging layer
LOG ONLY. Signal logic me koi change NAHI.
"""
import csv, os
from datetime import datetime
import pytz

NY = pytz.timezone("America/New_York")
SIGNALS_CSV = "signals.csv"
CLOSES_CSV  = "closes.csv"

SIGNAL_FIELDS = [
    "timestamp", "trade_id", "date", "hour_bucket",
    "side", "score", "entry", "sl", "tp1", "tp2", "atr",
    "risk_1share_usd", "reward_tp2_1share_usd", "rr_ratio",
    "rsi", "ema9", "ema21", "ema50", "vwap", "volx",
    "price_vs_e50_pct", "price_vs_vwap_pct",
    "price_vs_pdh_pct", "price_vs_pdl_pct",
    "price_vs_pmh_pct", "price_vs_pml_pct",
    "price_vs_orh_pct", "price_vs_orl_pct",
    "minutes_from_open", "premarket_gap_pct",
    "tags",
    # Extended context — LOG ONLY, not used in signal
    "mtf_15m_trend", "mtf_1h_trend", "mtf_alignment",
    "spy_change_pct", "qqq_change_pct", "market_regime",
]

CLOSE_FIELDS = [
    "trade_id", "side", "opened_at", "closed_at",
    "entry", "exit_ref", "sl", "tp1", "tp2",
    "result", "pnl_r", "duration_hours",
    "tp1_hit", "tp2_hit", "sl_hit", "original_atr",
]

def _ensure(path, fields):
    if not os.path.exists(path):
        with open(path, "w", newline="") as f:
            csv.DictWriter(f, fieldnames=fields).writeheader()

def _pct(a, b):
    if not a or not b: return ""
    return round((a - b) / b * 100, 3)

def _minutes_from_open(now):
    open_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    return int((now - open_t).total_seconds() / 60)

# ---- LOG-ONLY context fetchers (running average ~1-2s, only on signal) ----
def get_mtf_context():
    """15m + 1h trends. LOG ONLY — signal me use NAHI hota."""
    try:
        import yfinance as yf
        c = yf.Ticker("TSLA")
        def trend(df):
            if df is None or len(df) < 25: return "unknown"
            e9  = df["Close"].ewm(span=9,  adjust=False).mean().iloc[-1]
            e21 = df["Close"].ewm(span=21, adjust=False).mean().iloc[-1]
            return "up" if e9 > e21 else "down"
        t15 = trend(c.history(period="5d",  interval="15m").dropna())
        t1h = trend(c.history(period="10d", interval="1h").dropna())
        return {
            "mtf_15m_trend": t15,
            "mtf_1h_trend":  t1h,
            "mtf_alignment": "yes" if t15 == t1h and t15 != "unknown" else "no",
        }
    except Exception:
        return {"mtf_15m_trend": "err", "mtf_1h_trend": "err", "mtf_alignment": "err"}

def get_market_context():
    """SPY/QQQ direction. LOG ONLY."""
    try:
        import yfinance as yf
        def chg(sym):
            d = yf.Ticker(sym).history(period="1d", interval="5m").dropna()
            if not len(d): return None
            return round((d["Close"].iloc[-1] / d["Open"].iloc[0] - 1) * 100, 3)
        s, q = chg("SPY"), chg("QQQ")
        regime = "risk_on" if (s or 0) > 0 and (q or 0) > 0 else "risk_off"
        return {"spy_change_pct": s, "qqq_change_pct": q, "market_regime": regime}
    except Exception:
        return {"spy_change_pct": None, "qqq_change_pct": None, "market_regime": "err"}

# ---- Main loggers ----
def log_signal(trade_id, side, score, price, sl, tp1, tp2, atr, rsi,
               ema9, ema21, ema50, vwap, volx,
               pdc, pdh, pdl, pmh, pml, orh, orl,
               tags, now, bucket):
    _ensure(SIGNALS_CSV, SIGNAL_FIELDS)
    sl_dist = abs(price - sl)
    row = {
        "timestamp": now.isoformat(), "trade_id": trade_id,
        "date": str(now.date()), "hour_bucket": bucket,
        "side": side, "score": score,
        "entry": round(price, 2), "sl": round(sl, 2),
        "tp1": round(tp1, 2),  "tp2": round(tp2, 2),
        "atr": round(atr, 2),
        "risk_1share_usd": round(sl_dist, 2),
        "reward_tp2_1share_usd": round(abs(tp2 - price), 2),
        "rr_ratio": round(abs(tp2 - price) / sl_dist, 2) if sl_dist else "",
        "rsi": round(rsi, 1),
        "ema9": round(ema9, 2), "ema21": round(ema21, 2), "ema50": round(ema50, 2),
        "vwap": round(vwap, 2), "volx": round(volx, 2),
        "price_vs_e50_pct":  _pct(price, ema50),
        "price_vs_vwap_pct": _pct(price, vwap),
        "price_vs_pdh_pct":  _pct(price, pdh),
        "price_vs_pdl_pct":  _pct(price, pdl),
        "price_vs_pmh_pct":  _pct(price, pmh),
        "price_vs_pml_pct":  _pct(price, pml),
        "price_vs_orh_pct":  _pct(price, orh),
        "price_vs_orl_pct":  _pct(price, orl),
        "minutes_from_open": _minutes_from_open(now),
        "premarket_gap_pct": _pct(price, pdc),
        "tags": "|".join(tags),
    }
    row.update(get_mtf_context())
    row.update(get_market_context())
    with open(SIGNALS_CSV, "a", newline="") as f:
        csv.DictWriter(f, fieldnames=SIGNAL_FIELDS, extrasaction="ignore").writerow(row)

def log_close(trade: dict):
    _ensure(CLOSES_CSV, CLOSE_FIELDS)
    try:
        opened = datetime.fromisoformat(trade["opened_at"])
        closed = datetime.fromisoformat(trade["closed_at"]) if trade.get("closed_at") else datetime.now(NY)
        dur = round((closed - opened).total_seconds() / 3600, 2)
    except Exception:
        dur = ""
    exit_ref = trade.get("tp2") if trade.get("tp2_hit") else (trade.get("sl") if trade.get("sl_hit") else "")
    row = {
        "trade_id": trade["id"], "side": trade["side"],
        "opened_at": trade.get("opened_at"), "closed_at": trade.get("closed_at"),
        "entry": trade["entry"], "exit_ref": exit_ref,
        "sl": trade["sl"], "tp1": trade["tp1"], "tp2": trade["tp2"],
        "result": trade.get("result"), "pnl_r": trade.get("pnl_r"),
        "duration_hours": dur,
        "tp1_hit": trade.get("tp1_hit"), "tp2_hit": trade.get("tp2_hit"),
        "sl_hit": trade.get("sl_hit"), "original_atr": trade.get("atr"),
    }
    with open(CLOSES_CSV, "a", newline="") as f:
        csv.DictWriter(f, fieldnames=CLOSE_FIELDS, extrasaction="ignore").writerow(row)
          
