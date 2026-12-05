import os, json, time
import requests
import yfinance as yf
import pandas as pd
import pytz
from datetime import datetime, time as dtime, timedelta

# ============ CONFIG ============
TICKER              = "TSLA"
MAX_SIGNALS_PER_DAY = 3
MIN_RR              = 2.0          # min risk:reward
MIN_SCORE           = 6            # out of 10 — strict = fewer signals
TG_TOKEN            = os.environ.get("TG_TOKEN", "")
TG_CHAT             = os.environ.get("TG_CHAT_ID", "")
FINNHUB_KEY         = os.environ.get("FINNHUB_KEY", "")
STATE_FILE          = "state.json"
NY                  = pytz.timezone("America/New_York")
# ================================

def send(text):
    if not TG_TOKEN:
        print(text); return
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  json={"chat_id": TG_CHAT, "text": text,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True}, timeout=20)

def load_state():
    try:    return json.load(open(STATE_FILE))
    except: return {}

def save_state(s):
    json.dump(s, open(STATE_FILE, "w"))

# ---------- DATA ----------
def live_quote():
    if FINNHUB_KEY:
        try:
            r = requests.get(f"https://finnhub.io/api/v1/quote?symbol={TICKER}&token={FINNHUB_KEY}",
                             timeout=15).json()
            return float(r["c"]), float(r["pc"])
        except Exception: pass
    d = yf.Ticker(TICKER).history(period="1d", interval="1m")
    return float(d["Close"].iloc[-1]), float(d["Close"].iloc[0])

def intraday():
    df = yf.Ticker(TICKER).history(period="5d", interval="5m", prepost=True)
    if df.empty: return df
    df.index = df.index.tz_convert(NY)
    return df.dropna(subset=["Close"])

def daily():
    return yf.Ticker(TICKER).history(period="3mo", interval="1d").dropna()

def add_indicators(df):
    c = df["Close"]
    df["ema9"]   = c.ewm(span=9,  adjust=False).mean()
    df["ema21"]  = c.ewm(span=21, adjust=False).mean()
    df["ema50"]  = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).rolling(14).mean(); dn = (-d.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - 100/(1 + up/dn)
    tr = pd.concat([df["High"]-df["Low"],
                    (df["High"]-c.shift()).abs(),
                    (df["Low"]-c.shift()).abs()], axis=1).max(axis=1)
    df["atr"]   = tr.rolling(14).mean()
    df["volma"] = df["Volume"].rolling(20).mean()
    df["vwap"]  = (df["Volume"]*(df["High"]+df["Low"]+df["Close"])/3).cumsum() / df["Volume"].cumsum()
    return df

def get_levels(df_today, df_daily):
    prev = df_daily.iloc[-2]
    pdc, pdh, pdl = float(prev["Close"]), float(prev["High"]), float(prev["Low"])
    times = df_today.index.map(lambda t: t.time())
    pre  = df_today[[c < dtime(9,30) for c in times]]
    orr  = df_today[(times >= dtime(9,30)) & (times < dtime(9,45))]
    f = lambda s, fn: float(fn(s)) if len(s) else None
    return pdc, pdh, pdl, f(pre["High"], "max"), f(pre["Low"], "min"), \
           f(orr["High"], "max"), f(orr["Low"], "min")

# ---------- FUNDAMENTALS ----------
def earnings_info():
    t = yf.Ticker(TICKER); out = {"history": [], "next_date": None, "eps_est_next": None}
    try:
        ed = t.earnings_dates
        if ed is not None and not ed.empty:
            past = ed[ed["Reported EPS"].notna()].sort_index().tail(4)
            for dt, row in past.iterrows():
                out["history"].append({
                    "date": str(dt.date()),
                    "est": row.get("EPS Estimate"),
                    "act": row.get("Reported EPS"),
                    "sur": row.get("Surprise(%)")
                })
            fut = ed[ed["Reported EPS"].isna()].sort_index()
            if not fut.empty:
                out["next_date"] = str(fut.index[0].date())
                out["eps_est_next"] = fut.iloc[0].get("EPS Estimate")
    except Exception as e: print("earn", e)
    return out

def news_today():
    if not FINNHUB_KEY: return []
    try:
        today = datetime.utcnow().date()
        r = requests.get("https://finnhub.io/api/v1/company-news",
                         params={"symbol": TICKER, "from": today.isoformat(),
                                 "to": (today+timedelta(days=1)).isoformat(),
                                 "token": FINNHUB_KEY}, timeout=15).json()
        return r[:4]
    except Exception: return []

def smart_money():
    t = yf.Ticker(TICKER); out = {}
    try:
        if t.options:
            ch = t.option_chain(t.options[0])
            pv = ch.puts["volume"].sum(); cv = ch.calls["volume"].sum()
            out["pcr"] = round(pv/cv, 2) if cv else None
    except Exception: out["pcr"] = None
    try:
        info = t.info
        out["short_pct"] = info.get("shortPercentOfFloat")
        out["inst_pct"]  = info.get("heldPercentInstitutions")
    except Exception: pass
    try:
        ih = t.institutional_holders
        out["holders"] = [(r["Holder"][:14], float(r["% Out"]))
                          for _, r in ih.head(3).iterrows()] if ih is not None else []
    except Exception: out["holders"] = []
    return out

# ---------- ALERTS ----------
def fmt_earnings(earn):
    lines = ["📅 <b>EARNINGS</b>"]
    for h in earn["history"]:
        st = "✅ BEAT" if (h["sur"] or 0) > 0 else "❌ MISS"
        lines.append(f"   {h['date']}: Est ${h['est']} → Act ${h['act']} ({h['sur']:+.1f}%) {st}")
    if earn["next_date"]:
        lines.append(f"   ⚠️ Next: {earn['next_date']} (EPS est ${earn['eps_est_next']})")
    return "\n".join(lines)

def fmt_news(news):
    if not news: return "📰 <b>NEWS</b>\n   Koi major news nahi"
    lines = ["📰 <b>NEWS</b>"]
    for n in news:
        lines.append(f"   • {n['headline'][:70]} <i>({n['source']})</i>")
    return "\n".join(lines)

def fmt_sm(sm):
    pcr = sm.get("pcr")
    bias = "Bullish tilt" if pcr and pcr < 0.8 else ("Bearish tilt" if pcr and pcr > 1.2 else "Neutral")
    lines = [f"🐋 <b>SMART MONEY</b>",
             f"   Put/Call: {pcr} ({bias})" if pcr else "   Put/Call: N/A",
             f"   Short % float: {(sm.get('short_pct') or 0)*100:.2f}%",
             f"   Institutions: {(sm.get('inst_pct') or 0)*100:.1f}%"]
    if sm.get("holders"):
        lines.append("   Top: " + " · ".join(f"{h} {p:.1f}%" for h,p in sm["holders"]))
    return "\n".join(lines)

def open_briefing(price, pdc, pdh, pdl, pmh, pml, orh, orl, earn, news, sm):
    gap = (price - pdc)/pdc*100
    dirn = "GAP UP 🟢" if gap > .3 else ("GAP DOWN 🔴" if gap < -.3 else "FLAT ⚪")
    body = f"""🔔 <b>TSLA MARKET OPEN</b> — {datetime.now(NY).strftime('%a %d %b')}

💰 <b>${price:.2f}</b>   |   {dirn} {gap:+.2f}%
   Prev Close: ${pdc:.2f}
   Pre-Mkt:  H ${pmh:.2f}  L ${pml:.2f}

📈 <b>KEY LEVELS</b>
   PDH ${pdh:.2f}  |  PDL ${pdl:.2f}
   OR15m: {orh:.2f}–{orl:.2f}

{fmt_earnings(earn)}

{fmt_news(news)}

{fmt_sm(sm)}

🎯 <b>SCENARIOS</b>
   Bull &gt; ${pdh:.2f} → T {pdh*1.015:.2f}
   Bear &lt; ${pdl:.2f} → T {pdl*0.985:.2f}
   Beech me → no trade"""
    send(body)

def signal_alert(side, price, atr, notes, sm, earn):
    sl_d  = 1.5 * atr
    tp1_d = 3.0 * atr
    tp2_d = 5.0 * atr
    if side == "LONG":
        sl, tp1, tp2 = price - sl_d, price + tp1_d, price + tp2_d
        head = "🚀 <b>TSLA LONG</b>"
    else:
        sl, tp1, tp2 = price + sl_d, price - tp1_d, price - tp2_d
        head = "🔻 <b>TSLA SHORT</b>"
    rr = tp2_d / sl_d
    earn_note = f"\n⚠️ Earnings {earn['next_date']} — size chhoti rakho" if earn.get("next_date") else ""
    send(f"""{head} — Signal {notes['idx']}/{MAX_SIGNALS_PER_DAY}

Entry: <b>${price:.2f}</b>
SL:    ${sl:.2f}   ({sl_d:.2f})
TP1:   ${tp1:.2f}   (R:R 1:2 → 50% book)
TP2:   ${tp2:.2f}   (R:R 1:{rr:.1f})
<b>R:R = 1:{rr:.1f} ✅</b>

📊 RSI {notes['rsi']:.0f} | Vol {notes['volx']:.1f}x avg
✅ {' · '.join(notes['tags'])}
🐋 Put/Call {sm.get('pcr') or 'N/A'}{earn_note}

⚠️ 1% risk max. Not financial advice.""")
    send("")  # blank for readability — optional

# ---------- MAIN ----------
def run_once():
    st  = load_state()
    now = datetime.now(NY)
    df  = intraday()
    if df.empty: return

    price, _ = live_quote()
    pdc, pdh, pdl, pmh, pml, orh, orl = get_levels(df, daily())
    df = add_indicators(df)
    last = df.iloc[-1]
    atr, rsi = float(last["atr"]), float(last["rsi"])
    e9, e21, e50 = float(last["ema9"]), float(last["ema21"]), float(last["ema50"])
    vwap = float(last["vwap"])
    vol, volma = float(last["Volume"]), float(last["volma"])
    volx = vol / volma if volma else 1

    # -------- 1) OPEN BRIEFING (once per day) --------
    if dtime(9,25) <= now.time() <= dtime(9,45) and st.get("briefing_date") != str(now.date()):
        open_briefing(price, pdc, pdh, pdl, pmh, pml, orh, orl,
                      earnings_info(), news_today(), smart_money())
        st["briefing_date"] = str(now.date()); save_state(st)

    # -------- 2) SIGNAL COUNT CAP --------
    today = str(now.date())
    if st.get("sig_date") != today:
        st["sig_date"], st["sig_count"] = today, 0
    if st["sig_count"] >= MAX_SIGNALS_PER_DAY:
        return

    # -------- 3) SCORE --------
    long_s = short_s = 0; tags_l = []; tags_s = []
    if price > e50:  long_s += 1
    else:            short_s += 1
    if e9 > e21:     long_s += 1
    else:            short_s += 1
    if price > vwap: long_s += 1
    else:            short_s += 1
    if price > pdh:  long_s += 2; tags_l.append("PDH breakout")
    if price < pdl:  short_s += 2; tags_s.append("PDL breakdown")
    if pmh and price > pmh: long_s += 1; tags_l.append("PreMkt high")
    if pml and price < pml: short_s += 1; tags_s.append("PreMkt low")
    if orh and price > orh: long_s += 1; tags_l.append("OR breakout")
    if orl and price < orl: short_s += 1; tags_s.append("OR breakdown")
    if rsi > 55: long_s += 1
    if rsi < 45: short_s += 1
    if volx > 1.5:
        long_s += 1; short_s += 1; tags_l.append("Vol spike"); tags_s.append("Vol spike")

    # -------- 4) EMIT (score + cooldown) --------
    bucket = now.strftime("%Y%m%d%H")  # 1-hour cooldown per direction
    def fire(side, score, tags):
        if score < MIN_SCORE: return
        key = f"{side}{bucket}"
        if st.get(key): return
        st["sig_count"] += 1
        notes = {"idx": st["sig_count"], "rsi": rsi, "volx": volx, "tags": tags}
        signal_alert(side, price, atr, notes, smart_money(), earnings_info())
        st[key] = 1; save_state(st)

    if long_s > short_s:   fire("LONG",  long_s,  tags_l)
    elif short_s > long_s: fire("SHORT", short_s, tags_s)

if __name__ == "__main__":
    if os.getenv("LOOP") == "1":
        while True:
            try: run_once()
            except Exception as e: print("err", e)
            time.sleep(60)
    else:
        run_once()
