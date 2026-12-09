import os, sys, json, time
import requests
import yfinance as yf
import pandas as pd
import pytz
from datetime import datetime, time as dtime, timedelta
try:
    from signal_logger import log_signal, log_close
except ImportError:
    def log_signal(*a, **k): pass
    def log_close(*a, **k): pass

# ============ CONFIG ============
TICKER              = "TSLA"
MAX_SIGNALS_PER_DAY = 3
MIN_SCORE           = 6
SL_ATR              = 1.5
TP1_ATR             = 3.0
TP2_ATR             = 5.0
COOLDOWN_MIN        = 30
TG_TOKEN            = os.environ.get("TG_TOKEN", "")
TG_CHAT             = os.environ.get("TG_CHAT_ID", "")
FINNHUB_KEY         = os.environ.get("FINNHUB_KEY", "")
STATE_FILE          = "state.json"
TRADES_FILE         = "trades.json"
NY                  = pytz.timezone("America/New_York")
PKT                 = pytz.timezone("Asia/Karachi")
# ================================

# ============ WINDOWS (widened for GH cron delays) ============
BRIEF_START = dtime(9, 25)     # NY 09:25 = PKT 19:25
BRIEF_END   = dtime(11, 0)     # NY 11:00 = PKT 21:00  (95 min window)
EOD_START   = dtime(15, 50)    # NY 15:50 = PKT 01:50
EOD_END     = dtime(16, 30)    # NY 16:30 = PKT 02:30
SIG_START   = dtime(9, 35)     # NY 09:35 = PKT 19:35
SIG_END     = dtime(15, 50)    # NY 15:50 = PKT 01:50
# ============================================================

def send(text):
    if not TG_TOKEN:
        print(text); return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True}, timeout=20)
    except Exception as e:
        print("send err", e)

def load_json(f, default):
    try: return json.load(open(f))
    except: return default

def save_json(f, d):
    try: json.dump(d, open(f, "w"), indent=2)
    except Exception as e: print("save_json err", e)

def _market_open():
    now = datetime.now(NY)
    if now.weekday() >= 5: return False
    return dtime(9, 20) <= now.time() <= dtime(16, 30)

def _fresh(df, now, max_min=30):
    try:
        return (now - df.index[-1]).total_seconds()/60 <= max_min
    except Exception:
        return False

def _f(x, d=2):
    return f"{x:.{d}f}" if x is not None else "N/A"

# ---------- DATA ----------
def live_quote():
    if FINNHUB_KEY:
        try:
            r = requests.get(f"https://finnhub.io/api/v1/quote?symbol={TICKER}&token={FINNHUB_KEY}",
                             timeout=15).json()
            c = r.get("c")
            if c and float(c) > 0:
                return float(c), float(r.get("pc") or c)
        except Exception as e: print("finnhub err", e)
    try:
        d = yf.Ticker(TICKER).history(period="1d", interval="1m")
        if d is None or d.empty: return None, None
        return float(d["Close"].iloc[-1]), float(d["Close"].iloc[0])
    except Exception as e:
        print("live_quote err", e); return None, None

def intraday():
    try:
        df = yf.Ticker(TICKER).history(period="5d", interval="5m", prepost=True)
        if df is None or df.empty: return None
        df.index = df.index.tz_convert(NY)
        df = df.dropna(subset=["Close"])
        return df if not df.empty else None
    except Exception as e:
        print("intraday err", e); return None

def daily():
    """Returns completed daily bars only (today's partial bar excluded)."""
    try:
        d = yf.Ticker(TICKER).history(period="3mo", interval="1d").dropna()
        if d is None or d.empty: return None
        try:
            today = datetime.now(NY).date()
            d = d[d.index.date < today]
        except Exception:
            pass
        return d if not d.empty else None
    except Exception as e:
        print("daily err", e); return None

def add_indicators(df):
    c = df["Close"]
    df["ema9"]  = c.ewm(span=9,  adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    d = c.diff()
    up = d.clip(lower=0).rolling(14).mean()
    dn = (-d.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - 100/(1 + up/dn)
    tr = pd.concat([df["High"]-df["Low"],
                    (df["High"]-c.shift()).abs(),
                    (df["Low"]-c.shift()).abs()], axis=1).max(axis=1)
    df["atr"]   = tr.rolling(14).mean()
    df["volma"] = df["Volume"].rolling(20).mean()
    df["vwap"]  = (df["Volume"]*(df["High"]+df["Low"]+df["Close"])/3).cumsum() / df["Volume"].cumsum()
    return df

def _safe_lvl(s, fn):
    try:
        s2 = s.dropna()
        return float(fn(s2)) if len(s2) else None
    except Exception:
        return None

def get_levels(df_today, df_daily):
    if df_daily is None or len(df_daily) < 1:
        return (None,) * 7
    prev = df_daily.iloc[-1]
    pdc, pdh, pdl = float(prev["Close"]), float(prev["High"]), float(prev["Low"])
    times = df_today.index.map(lambda t: t.time())
    pre  = df_today[[c < dtime(9,30) for c in times]]
    orr  = df_today[(times >= dtime(9,30)) & (times < dtime(9,45))]
    return (pdc, pdh, pdl,
            _safe_lvl(pre["High"], max), _safe_lvl(pre["Low"], min),
            _safe_lvl(orr["High"], max), _safe_lvl(orr["Low"], min))

# ---------- FUNDAMENTALS ----------
def earnings_info():
    t = yf.Ticker(TICKER)
    out = {"history": [], "next_date": None, "eps_est_next": None}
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
        today = datetime.now(pytz.utc).date()
        r = requests.get("https://finnhub.io/api/v1/company-news",
            params={"symbol": TICKER, "from": today.isoformat(),
                    "to": (today+timedelta(days=1)).isoformat(),
                    "token": FINNHUB_KEY}, timeout=15).json()
        return r[:4] if isinstance(r, list) else []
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

# ---------- TRADE TRACKING ----------
def load_trades(): return load_json(TRADES_FILE, {"trades": []})
def save_trades(t): save_json(TRADES_FILE, t)

def register_trade(side, entry, sl, tp1, tp2, atr):
    t = load_trades()
    tid = f"T{len(t['trades'])+1:03d}"
    t['trades'].append({
        "id": tid, "date": str(datetime.now(NY).date()),
        "side": side, "entry": round(entry,2), "sl": round(sl,2),
        "tp1": round(tp1,2), "tp2": round(tp2,2), "atr": round(atr,2),
        "status": "OPEN", "tp1_hit": False, "tp2_hit": False, "sl_hit": False,
        "opened_at": datetime.now(NY).isoformat(),
        "closed_at": None, "result": None, "pnl_r": None
    })
    save_trades(t); return tid

def check_open_trades(price):
    t = load_trades(); updates = []
    for tr in t['trades']:
        if tr['status'] != 'OPEN': continue
        try:
            opened = datetime.fromisoformat(tr['opened_at'])
            if (datetime.now(NY) - opened).days > 5:
                tr['status']='CLOSED'; tr['result']='EXPIRED'; tr['pnl_r']=0.0
                tr['closed_at']=datetime.now(NY).isoformat()
                updates.append(tr); continue
        except Exception: pass
        if tr['side'] == 'LONG':
            if price <= tr['sl']:
                tr['status']='CLOSED'; tr['sl_hit']=True; tr['result']='LOSS'; tr['pnl_r']=-1.0
                tr['closed_at']=datetime.now(NY).isoformat(); updates.append(tr)
            elif price >= tr['tp2']:
                tr['status']='CLOSED'; tr['tp2_hit']=True; tr['result']='WIN_TP2'
                tr['pnl_r']=round((tr['tp2']-tr['entry'])/(tr['entry']-tr['sl']),2)
                tr['closed_at']=datetime.now(NY).isoformat(); updates.append(tr)
            elif price >= tr['tp1'] and not tr['tp1_hit']:
                tr['tp1_hit']=True; tr['sl']=tr['entry']; updates.append(tr)
        else:
            if price >= tr['sl']:
                tr['status']='CLOSED'; tr['sl_hit']=True; tr['result']='LOSS'; tr['pnl_r']=-1.0
                tr['closed_at']=datetime.now(NY).isoformat(); updates.append(tr)
            elif price <= tr['tp2']:
                tr['status']='CLOSED'; tr['tp2_hit']=True; tr['result']='WIN_TP2'
                tr['pnl_r']=round((tr['entry']-tr['tp2'])/(tr['sl']-tr['entry']),2)
                tr['closed_at']=datetime.now(NY).isoformat(); updates.append(tr)
            elif price <= tr['tp1'] and not tr['tp1_hit']:
                tr['tp1_hit']=True; tr['sl']=tr['entry']; updates.append(tr)
    save_trades(t)
    for tr in updates:
        try: trade_update_alert(tr)
        except Exception as _e: print("alert err", _e)
        if tr.get("status") == "CLOSED":
            try: log_close(tr)
            except Exception as _e: print("log_close err", _e)

def trade_update_alert(tr):
    if tr['result'] == 'WIN_TP2':
        send(f"""🎯 <b>TP2 HIT — {tr['id']}</b>
{tr['side']} closed at TP2
Entry ${tr['entry']:.2f} → TP2 ${tr['tp2']:.2f}
<b>+{tr['pnl_r']:.2f}R</b> ✅""")
    elif tr['result'] == 'LOSS':
        send(f"""❌ <b>STOPPED — {tr['id']}</b>
{tr['side']} hit SL
Entry ${tr['entry']:.2f} → SL ${tr['sl']:.2f}
<b>-1.00R</b>""")
    elif tr.get('tp1_hit') and tr['status'] == 'OPEN':
        send(f"""⚡ <b>{tr['id']} TP1 HIT</b>
{tr['side']} entry ${tr['entry']:.2f} → TP1 ${tr['tp1']:.2f}
<b>SL moved to breakeven</b>
50% book karo, baqi TP2 tak""")

def stats_text():
    trades = load_trades()['trades']
    closed = [x for x in trades if x['status'] == 'CLOSED']
    wins   = [x for x in closed if x['result'] == 'WIN_TP2']
    losses = [x for x in closed if x['result'] == 'LOSS']
    opened = [x for x in trades if x['status'] == 'OPEN']
    total_r = sum(x['pnl_r'] for x in closed if x['pnl_r'] is not None)
    wr = len(wins)/len(closed)*100 if closed else 0
    msg = f"""📊 <b>TSLA BOT STATS</b>
<b>Total Signals:</b> {len(trades)}
<b>Closed:</b> {len(closed)}  |  <b>Open:</b> {len(opened)}
<b>Wins (TP2):</b> {len(wins)}
<b>Losses (SL):</b> {len(losses)}
<b>Win Rate:</b> {wr:.1f}%
<b>Total P&L:</b> {total_r:+.2f}R

<b>Last 5 Trades:</b>"""
    for x in trades[-5:]:
        emoji = {"WIN_TP2":"✅","LOSS":"❌","EXPIRED":"⚪","OPEN":"🟡"}.get(x['result'] or 'OPEN','?')
        pnl = f"{x['pnl_r']:+.2f}R" if x['pnl_r'] is not None else "open"
        msg += f"\n{emoji} {x['id']} {x['side']} {x['date']} — {pnl}"
    if len(trades) == 0:
        msg += "\n\nPehla signal abhi nahi aya. Market open hone par aayega."
    return msg

# ---------- ALERTS ----------
def fmt_earnings(earn):
    lines = ["📅 <b>EARNINGS</b>"]
    if not earn["history"]:
        lines.append("   Koi recent earnings report nahi")
    for h in earn["history"]:
        sur = h.get("sur")
        sur_str = f"{sur:+.1f}%" if isinstance(sur, (int, float)) else "N/A"
        st = "✅ BEAT" if (sur or 0) > 0 else ("❌ MISS" if (sur or 0) < 0 else "⚪ INLINE")
        lines.append(f"   {h['date']}: Est ${h['est']} → Act ${h['act']} ({sur_str}) {st}")
    if earn["next_date"]:
        lines.append(f"   ⚠️ Next: {earn['next_date']} (EPS est ${earn['eps_est_next']})")
    return "\n".join(lines)

def fmt_news(news):
    if not news:
        return "📰 <b>NEWS</b>\n   Koi major news nahi"
    return "📰 <b>NEWS</b>\n" + "\n".join(
        f"   • {n.get('headline','')[:70]} <i>({n.get('source','')})</i>" for n in news)

def fmt_sm(sm):
    pcr = sm.get("pcr")
    bias = "Bullish tilt" if pcr and pcr < 0.8 else ("Bearish tilt" if pcr and pcr > 1.2 else "Neutral")
    lines = ["🐋 <b>SMART MONEY</b>",
             f"   Put/Call: {pcr} ({bias})" if pcr else "   Put/Call: N/A",
             f"   Short % float: {(sm.get('short_pct') or 0)*100:.2f}%",
             f"   Institutions: {(sm.get('inst_pct') or 0)*100:.1f}%"]
    if sm.get("holders"):
        lines.append("   Top: " + " · ".join(f"{h} {p:.1f}%" for h,p in sm["holders"]))
    return "\n".join(lines)

def open_briefing(price, pdc, pdh, pdl, pmh, pml, orh, orl, earn, news, sm):
    gap = (price - pdc)/pdc*100
    dirn = "GAP UP 🟢" if gap > .3 else ("GAP DOWN 🔴" if gap < -.3 else "FLAT ⚪")
    send(f"""🔔 <b>TSLA MARKET OPEN</b> — {datetime.now(NY).strftime('%a %d %b')}

💰 <b>${price:.2f}</b>   |   {dirn} {gap:+.2f}%
   Prev Close: ${pdc:.2f}
   Pre-Mkt:  H ${_f(pmh)}  L ${_f(pml)}

📈 <b>KEY LEVELS</b>
   PDH ${pdh:.2f}  |  PDL ${pdl:.2f}
   OR15m: {_f(orh)}–{_f(orl)}

{fmt_earnings(earn)}

{fmt_news(news)}

{fmt_sm(sm)}

🎯 <b>SCENARIOS</b>
   Bull &gt; ${pdh:.2f} → T {pdh*1.015:.2f}
   Bear &lt; ${pdl:.2f} → T {pdl*0.985:.2f}
   Beech me → no trade""")

def signal_alert(side, price, atr, notes, sm, earn, tid):
    sl_d, tp1_d, tp2_d = SL_ATR*atr, TP1_ATR*atr, TP2_ATR*atr
    if side == "LONG":
        sl, tp1, tp2 = price-sl_d, price+tp1_d, price+tp2_d; head="🚀 <b>TSLA LONG</b>"
    else:
        sl, tp1, tp2 = price+sl_d, price-tp1_d, price-tp2_d; head="🔻 <b>TSLA SHORT</b>"
    rr = tp2_d/sl_d
    earn_note = f"\n⚠️ Earnings {earn['next_date']} — size chhoti rakho" if earn.get("next_date") else ""
    send(f"""{head} — {tid} — Signal {notes['idx']}/{MAX_SIGNALS_PER_DAY}

Entry: <b>${price:.2f}</b>
SL:    ${sl:.2f}   (1.5 ATR)
TP1:   ${tp1:.2f}   (R:R 1:2 → 50% book)
TP2:   ${tp2:.2f}   (R:R 1:{rr:.1f})
<b>R:R = 1:{rr:.1f} ✅</b>

📊 RSI {notes['rsi']:.0f} | Vol {notes['volx']:.1f}x avg
✅ {' · '.join(notes['tags'])}
🐋 Put/Call {sm.get('pcr') or 'N/A'}{earn_note}

⚠️ 1% risk max. Not financial advice.""")

# ---------- MAIN ----------
def run_once():
    st  = load_json(STATE_FILE, {})
    now = datetime.now(NY)

    df = intraday()
    if df is None or df.empty:
        print("No intraday data — skipping."); return

    if not _fresh(df, now, 30):
        print(f"Stale data (last bar {df.index[-1]}) — skipping."); return

    price, _ = live_quote()
    if price is None:
        print("No live quote — skipping."); return

    check_open_trades(price)

    dly = daily()
    levels = get_levels(df, dly)
    if levels[0] is None:
        print("Insufficient daily data — skipping."); return
    pdc, pdh, pdl, pmh, pml, orh, orl = levels

    df = add_indicators(df)
    last = df.iloc[-1]
    atr, rsi = float(last["atr"]), float(last["rsi"])
    if pd.isna(atr) or pd.isna(rsi) or atr <= 0:
        print("Indicators not ready — skipping."); return
    e9, e21, e50 = float(last["ema9"]), float(last["ema21"]), float(last["ema50"])
    vwap = float(last["vwap"])
    vol, volma = float(last["Volume"]), float(last["volma"])
    volx = vol/volma if volma else 1

    # 1) OPEN BRIEFING — WIDE window (95 min) for GH cron delays
    if BRIEF_START <= now.time() <= BRIEF_END and st.get("briefing_date") != str(now.date()):
        try:
            open_briefing(price, pdc, pdh, pdl, pmh, pml, orh, orl,
                          earnings_info(), news_today(), smart_money())
            st["briefing_date"] = str(now.date()); save_json(STATE_FILE, st)
            print(f"=== BRIEFING SENT @ NY {now.strftime('%H:%M')} ===")
        except Exception as e: print("briefing err", e)

    # 2) DAILY CLOSE SUMMARY — WIDE window
    today = str(now.date())
    if EOD_START <= now.time() <= EOD_END and st.get("eod_date") != today:
        try:
            send(stats_text().replace("TSLA BOT STATS","TSLA — MARKET CLOSE SUMMARY"))
            st["eod_date"] = today; save_json(STATE_FILE, st)
            print(f"=== EOD SENT @ NY {now.strftime('%H:%M')} ===")
        except Exception as e: print("eod err", e)

    # 3) SIGNAL CAP (state-based)
    if st.get("sig_date") != today:
        st["sig_date"], st["sig_count"] = today, 0
    if st["sig_count"] >= MAX_SIGNALS_PER_DAY:
        print(f"=== SIGNAL CAP REACHED ({st['sig_count']}/{MAX_SIGNALS_PER_DAY}) ===")
        return

    # Market hours guard
    if not (SIG_START <= now.time() <= SIG_END):
        return

    # 4) HARD COOLDOWN — trades.json based defense
    try:
        all_trades = load_trades()['trades']
        open_trades = [t for t in all_trades if t.get('status') == 'OPEN']
        if open_trades:
            last_open = open_trades[-1]
            age_min = (datetime.now(NY) - datetime.fromisoformat(last_open['opened_at'])).total_seconds() / 60
            if age_min < COOLDOWN_MIN:
                print(f"=== COOLDOWN: {last_open['id']} open {age_min:.0f}min ago < {COOLDOWN_MIN}min ===")
                return
    except Exception as e:
        print("cooldown check err", e)

    # 5) SCORE
    long_s = short_s = 0; tl=[]; ts=[]
    if price>e50: long_s+=1
    else:         short_s+=1
    if e9>e21:    long_s+=1
    else:         short_s+=1
    if price>vwap: long_s+=1
    else:          short_s+=1
    if price>pdh:  long_s+=2;  tl.append("PDH breakout")
    if price<pdl:  short_s+=2; ts.append("PDL breakdown")
    if pmh and price>pmh: long_s+=1;  tl.append("PreMkt high")
    if pml and price<pml: short_s+=1; ts.append("PreMkt low")
    if orh and price>orh: long_s+=1;  tl.append("OR breakout")
    if orl and price<orl: short_s+=1; ts.append("OR breakdown")
    if rsi>55: long_s+=1
    if rsi<45: short_s+=1
    if volx>1.5: long_s+=1; short_s+=1; tl.append("Vol spike"); ts.append("Vol spike")

    # SCORE VISIBILITY
    print(f"=== SCORE === LONG={long_s} | SHORT={short_s} (need {MIN_SCORE})")
    print(f"=== TAGS === L:{tl} | S:{ts}")
    print(f"=== PRICE ${price:.2f} | PDC ${pdc:.2f} | PDH ${pdh:.2f} | PDL ${pdl:.2f}")
    print(f"=== IND === RSI {rsi:.1f} | volx {volx:.1f} | ATR {atr:.2f}")

    bucket = now.strftime("%Y%m%d%H")
    def fire(side, score, tags):
        if score < MIN_SCORE: return
        key = f"{side}{bucket}"
        if st.get(key): return
        st["sig_count"] += 1
        sl_d, tp1_d, tp2_d = SL_ATR*atr, TP1_ATR*atr, TP2_ATR*atr
        if side=="LONG":  sl,tp1,tp2 = price-sl_d, price+tp1_d, price+tp2_d
        else:             sl,tp1,tp2 = price+sl_d, price-tp1_d, price-tp2_d
        tid = register_trade(side, price, sl, tp1, tp2, atr)
        notes = {"idx": st["sig_count"], "rsi": rsi, "volx": volx, "tags": tags}
        try:
            signal_alert(side, price, atr, notes, smart_money(), earnings_info(), tid)
            print(f"=== SIGNAL FIRED {side} {tid} @ ${price:.2f} ===")
        except Exception as e: print("signal_alert err", e)
        try:
            log_signal(tid, side, score, price, sl, tp1, tp2, atr, rsi,
                       e9, e21, e50, vwap, volx, pdc, pdh, pdl,
                       pmh, pml, orh, orl, tags, now, bucket)
        except Exception as _e: print("log_signal err", _e)
        st[key]=1; save_json(STATE_FILE, st)

    if long_s > short_s:
        print(f"=== {'FIRE' if long_s>=MIN_SCORE else 'SKIP'} LONG (score {long_s}) ===")
        fire("LONG",  long_s,  tl)
    elif short_s > long_s:
        print(f"=== {'FIRE' if short_s>=MIN_SCORE else 'SKIP'} SHORT (score {short_s}) ===")
        fire("SHORT", short_s, ts)
    else:
        print("=== SKIP — LONG == SHORT (tie) ===")

if __name__ == "__main__":
    now = datetime.now(NY)
    pk = now.astimezone(PKT)
    print(f"=== NY TIME === {now.strftime('%a %d %b %H:%M %Z')}")
    print(f"=== PKT TIME === {pk.strftime('%a %d %b %H:%M PKT')}")
    print(f"=== MARKET OPEN? === {_market_open()}")
    print(f"=== MODE === {os.getenv('MODE','normal')} | FORCE === {os.getenv('FORCE','0')}")
    print(f"=== WINDOWS ===")
    print(f"    Briefing: NY {BRIEF_START.strftime('%H:%M')}-{BRIEF_END.strftime('%H:%M')} = PKT 19:25-21:00")
    print(f"    Signals:  NY {SIG_START.strftime('%H:%M')}-{SIG_END.strftime('%H:%M')} = PKT 19:35-01:50")
    print(f"    EOD:      NY {EOD_START.strftime('%H:%M')}-{EOD_END.strftime('%H:%M')} = PKT 01:50-02:30")
    print("====================================================")

    mode = os.getenv("MODE", "normal")

    if mode == "stats":
        send(stats_text())
    elif os.getenv("LOOP") == "1":
        while True:
            try: run_once()
            except Exception as e: print("err", e)
            time.sleep(60)
    else:
        if os.getenv("FORCE") != "1" and not _market_open():
            print("=== SKIP: Market closed — kuch nahi fire hoga ===")
            print("=== Next window: PKT 19:25 (briefing) / 19:35 (signals) ===")
            sys.exit(0)
        run_once()
