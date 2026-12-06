"""
TSLA Bot — Analysis report
Chalao: python analyze.py
20+ trades ke baad — full stats milenge
"""
import json
import pandas as pd
from signal_logger import SIGNALS_CSV

def bar(v, total, width=20):
    if total == 0: return ""
    n = int(v / total * width)
    return "█" * n + "░" * (width - n)

def analyze():
    print("=" * 64)
    print("  TSLA BOT — ANALYSIS REPORT")
    print("=" * 64)

    try:
        trades = json.load(open("trades.json")).get("trades", [])
    except FileNotFoundError:
        print("\n⚠️ trades.json nahi mili. Monday ke baad chalao.")
        return

    if not trades:
        print("\n⚠️ Koi trades nahi. Monday ke baad chalao.")
        return

    closed = [t for t in trades if t["status"] == "CLOSED"]
    opens  = [t for t in trades if t["status"] == "OPEN"]
    wins   = [t for t in closed if t["result"] == "WIN_TP2"]
    losses = [t for t in closed if t["result"] == "LOSS"]
    expir  = [t for t in closed if t["result"] == "EXPIRED"]
    total_r = sum(t["pnl_r"] or 0 for t in closed)
    wr = len(wins) / len(closed) * 100 if closed else 0
    avg_r = total_r / len(closed) if closed else 0

    print(f"\n📊 BASIC")
    print(f"   Total Signals   : {len(trades)}")
    print(f"   Closed / Open   : {len(closed)} / {len(opens)}")
    print(f"   Wins (TP2)      : {len(wins)}")
    print(f"   Losses (SL)     : {len(losses)}")
    print(f"   Expired         : {len(expir)}")
    print(f"   Win Rate        : {wr:.1f}%   {bar(len(wins), len(closed))}")
    print(f"   Total P&L       : {total_r:+.2f}R")
    print(f"   Avg R / trade   : {avg_r:+.3f}R")

    print(f"\n📈 BY DIRECTION")
    for side in ("LONG", "SHORT"):
        s = [t for t in closed if t["side"] == side]
        w = [t for t in s if t["result"] == "WIN_TP2"]
        if s:
            rate = len(w) / len(s) * 100
            print(f"   {side:5}: {len(w)}/{len(s)} = {rate:5.1f}%   {bar(len(w), len(s), 15)}")

    # MTF / Market regime analysis (needs signals.csv)
    try:
        sigs = pd.read_csv(SIGNALS_CSV)
        if not sigs.empty and "trade_id" in sigs.columns:
            sig_m = sigs.set_index("trade_id").to_dict("index")
            rows = []
            for t in closed:
                sid = t["id"]
                if sid in sig_m:
                    rows.append({
                        "result": t["result"], "pnl_r": t["pnl_r"] or 0,
                        "mtf_alignment": sig_m[sid].get("mtf_alignment"),
                        "market_regime": sig_m[sid].get("market_regime"),
                        "minutes_from_open": sig_m[sid].get("minutes_from_open"),
                        "score": t.get("result") and sig_m[sid].get("score"),
                    })
            if rows:
                df = pd.DataFrame(rows)

                if "mtf_alignment" in df.columns:
                    print(f"\n🎯 MTF ALIGNMENT IMPACT (log-only, tested post-hoc)")
                    for val in ("yes", "no"):
                        sub = df[df["mtf_alignment"] == val]
                        if len(sub):
                            w = (sub["result"] == "WIN_TP2").sum()
                            print(f"   15m+1h aligned={val:3} : {w}/{len(sub)} = {w/len(sub)*100:5.1f}%")
                            print(f"                          Avg R = {sub['pnl_r'].mean():+.2f}R")

                if "market_regime" in df.columns:
                    print(f"\n🌍 MARKET REGIME IMPACT (log-only)")
                    for reg in df["market_regime"].dropna().unique():
                        sub = df[df["market_regime"] == reg]
                        w = (sub["result"] == "WIN_TP2").sum()
                        print(f"   {reg:10}: {w}/{len(sub)} = {w/len(sub)*100:5.1f}%")

                if "minutes_from_open" in df.columns:
                    print(f"\n⏰ TIME-OF-DAY")
                    df["bucket"] = pd.cut(
                        pd.to_numeric(df["minutes_from_open"], errors="coerce"),
                        bins=[0, 30, 60, 120, 240, 400],
                        labels=["9:30-10:00", "10:00-10:30", "10:30-11:30", "11:30-13:30", "13:30-16:00"],
                    )
                    for b, sub in df.groupby("bucket", observed=True):
                        if len(sub):
                            w = (sub["result"] == "WIN_TP2").sum()
                            print(f"   {b:12}: {w}/{len(sub)} = {w/len(sub)*100:5.1f}%")
    except FileNotFoundError:
        print(f"\n   ⓘ {SIGNALS_CSV} abhi nahi bana (pehla trade ke baad banega)")
    except Exception as e:
        print(f"\n   ⚠️ Extra analysis error: {e}")

    # Recommendations
    print(f"\n💡 STATUS")
    if len(closed) < 10:
        print(f"   ⏳ Baseline collecting ({len(closed)}/10 trades)")
        print(f"   ➡️  {10 - len(closed)} trades aur chahiye for clean stats")
    elif wr >= 55:
        print(f"   ✅ Win rate {wr:.0f}% ≥ 55% — PROFITABLE")
        print(f"   ➡️  Next: Week 3 me ek feature add karo (MTF likely best)")
    elif wr >= 45:
        print(f"   🟡 Win rate {wr:.0f}% — borderline")
        print(f"   ➡️  More data chahiye ya ONE improvement")
    else:
        print(f"   ❌ Win rate {wr:.0f}% — rules review karo")
        print(f"   ➡️  Market regime dekho, SL/TP tweak karo")

    print("=" * 64)

if __name__ == "__main__":
    analyze()
              
