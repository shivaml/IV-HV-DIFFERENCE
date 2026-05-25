"""
BSM Two-Way Volatility Arbitrage Strategy — Flask Backend
"""
from flask import Flask, jsonify, send_from_directory
from flask_cors import CORS
import yfinance as yf
import pandas as pd
import numpy as np
import threading
import time
from datetime import datetime, timezone

app = Flask(__name__, static_folder=".")
CORS(app)

INITIAL_CAPITAL = 1000.0
HV_LENGTH       = 20
IV_PROXY_LEN    = 10
VOL_THRESHOLD   = 3.0
SL_PCT          = 3.0
SYMBOLS         = {"BTC": "BTC-USD", "ETH": "ETH-USD"}
CACHE_TTL       = 300

_cache        = {}
_cache_lock   = threading.RLock()   
_build_lock   = threading.Lock()   
_last_refresh = 0


def fetch_ohlcv(ticker: str) -> pd.DataFrame:
    tk = yf.Ticker(ticker)
    df = tk.history(period="60d", interval="30m", auto_adjust=True)
    if df.empty:
        raise ValueError(f"No data for {ticker}")
    df.index = pd.to_datetime(df.index, utc=True)
    df = df[["Open","High","Low","Close","Volume"]].copy()
    df.columns = ["open","high","low","close","volume"]
    df.dropna(inplace=True)
    return df


def fetch_live_quote(ticker: str) -> dict:
    try:
        fi    = yf.Ticker(ticker).fast_info
        price = float(fi.last_price     or 0)
        prev  = float(fi.previous_close or price)
        return {
            "price":      round(price, 4),
            "prev_close": round(prev, 4),
            "day_high":   round(float(fi.day_high  or price), 4),
            "day_low":    round(float(fi.day_low   or price), 4),
            "volume":     float(fi.three_month_average_volume or 0),
            "market_cap": float(fi.market_cap or 0),
            "change_pct": round((price - prev) / prev * 100, 4) if prev else 0.0,
        }
    except Exception as e:
        return {"price":0,"prev_close":0,"day_high":0,"day_low":0,
                "volume":0,"market_cap":0,"change_pct":0,"error":str(e)}


def compute_volatility(df: pd.DataFrame) -> pd.DataFrame:
    """
    Pine Script mirror:
      log_returns = math.log(close / close[1])
      realized_vol = ta.stdev(log_returns, 20) * math.sqrt(252)
      atr_vol = (ta.atr(14) / close) * math.sqrt(252)
      iv_proxy = ta.ema(atr_vol, 10)
      iv_hv_spread = (iv_proxy - realized_vol) * 100

    hv and iv_proxy stored as % (already ×100) for display.
    iv_hv_spread is the raw Pine spread value (already in %).
    """
    SQRT252 = np.sqrt(252)
    df = df.copy()
    df["log_ret"] = np.log(df["close"] / df["close"].shift(1))

    # FIX: ddof=0 matches Pine's ta.stdev (population std)
    hv_raw = df["log_ret"].rolling(HV_LENGTH).std(ddof=0) * SQRT252

    prev_c    = df["close"].shift(1)
    df["tr"]  = np.maximum(df["high"]-df["low"],
                 np.maximum((df["high"]-prev_c).abs(),(df["low"]-prev_c).abs()))
    # Pine ta.atr = RMA = EWM alpha=1/length
    df["atr14"]    = df["tr"].ewm(alpha=1/14, adjust=False).mean()
    iv_raw_atr     = (df["atr14"] / df["close"]) * SQRT252
    iv_raw         = iv_raw_atr.ewm(span=IV_PROXY_LEN, adjust=False).mean()


    df["hv"]          = hv_raw  * 100          
    df["iv_proxy"]    = iv_raw  * 100
    df["iv_hv_spread"]= (iv_raw - hv_raw) * 100  

    df.drop(columns=["log_ret","tr","atr14"], inplace=True, errors="ignore")
    df.dropna(inplace=True)
    return df


def run_backtest(df: pd.DataFrame, coin: str, capital: float) -> dict:
    trades, equity_curve = [], []
    equity   = capital
    pos_dir  = None
    pos_ep   = 0.0
    pos_ts   = None
    pos_bar  = 0
    pos_size = 0.0
    pos_sprd = 0.0

    dates = df.index.tolist()
    rows  = df.to_dict("records")

    for i, (row, ts) in enumerate(zip(rows, dates)):
        spread = float(row["iv_hv_spread"])  # already in %
        close  = float(row["close"])
        high   = float(row["high"])
        low    = float(row["low"])

        week_changed = False
        if i > 0:
            try:
                week_changed = ts.isocalendar()[1] != dates[i-1].isocalendar()[1]
            except Exception:
                pass
        if pos_dir == "short":
            sl    = pos_ep * (1 + SL_PCT/100)
            sl_hit = high >= sl
            ex_cond = spread <= 0 or week_changed
            if sl_hit or ex_cond:
                ep2   = sl if sl_hit else close
                pnl_p = (pos_ep - ep2) / pos_ep
                pnl_a = pos_size * pnl_p
                equity += pnl_a
                trades.append({
                    "coin": coin, "direction": "SHORT",
                    "entry_ts": pos_ts.isoformat(), "exit_ts": ts.isoformat(),
                    "entry_price": round(pos_ep, 4), "exit_price": round(float(ep2), 4),
                    "size": round(pos_size, 4),
                    "pnl_abs": round(float(pnl_a), 4),
                    "pnl_pct": round(float(pnl_p*100), 4),
                    "exit_reason": "Stop Loss Hit" if sl_hit else
                                   "Weekly Expiry" if week_changed else "Edge Closed",
                    "duration_bars": i - pos_bar,
                    "iv_spread": round(pos_sprd, 4),
                })
                pos_dir = None

        elif pos_dir == "long":
            sl    = pos_ep * (1 - SL_PCT/100)
            sl_hit = low <= sl
            ex_cond = spread >= 0 or week_changed
            if sl_hit or ex_cond:
                ep2   = sl if sl_hit else close
                pnl_p = (ep2 - pos_ep) / pos_ep
                pnl_a = pos_size * pnl_p
                equity += pnl_a
                trades.append({
                    "coin": coin, "direction": "LONG",
                    "entry_ts": pos_ts.isoformat(), "exit_ts": ts.isoformat(),
                    "entry_price": round(pos_ep, 4), "exit_price": round(float(ep2), 4),
                    "size": round(pos_size, 4),
                    "pnl_abs": round(float(pnl_a), 4),
                    "pnl_pct": round(float(pnl_p*100), 4),
                    "exit_reason": "Stop Loss Hit" if sl_hit else
                                   "Weekly Expiry" if week_changed else "Edge Closed",
                    "duration_bars": i - pos_bar,
                    "iv_spread": round(pos_sprd, 4),
                })
                pos_dir = None

        # ── Entries ────────────────────────────────────────────────────
        if pos_dir is None:
            size = max(equity * 0.95, 0)
            if spread > VOL_THRESHOLD:
                pos_dir, pos_ep, pos_ts, pos_bar = "short", close, ts, i
                pos_size, pos_sprd = size, spread
            elif spread < -VOL_THRESHOLD:
                pos_dir, pos_ep, pos_ts, pos_bar = "long", close, ts, i
                pos_size, pos_sprd = size, spread

        equity_curve.append({"ts": ts.isoformat(), "equity": round(float(equity), 4)})

    step = max(1, len(equity_curve) // 600)
    return {
        "trades":       trades,
        "equity_curve": equity_curve[::step],
        "final_equity": round(float(equity), 4),
    }


def calc_metrics(trades: list, equity_curve: list, initial: float) -> dict:
    if not trades:
        return {"win_rate":0,"profit_factor":0,"max_drawdown":0,"sharpe_ratio":0,
                "gross_win":0,"gross_loss":0,"total_trades":0,"wins":0,"losses":0,
                "current_equity":round(float(initial),2),"total_pnl_pct":0,"total_pnl_abs":0}

    wins   = [t for t in trades if t["pnl_abs"] >= 0]
    losses = [t for t in trades if t["pnl_abs"] <  0]
    gw     = sum(t["pnl_abs"] for t in wins)
    gl     = abs(sum(t["pnl_abs"] for t in losses))

    rets   = [t["pnl_pct"]/100 for t in trades]
    avg_r  = float(np.mean(rets))
    std_r  = float(np.std(rets)) or 1.0
    sharpe = float(avg_r / std_r * np.sqrt(252))

    peak = float(initial); mdd = 0.0
    for pt in equity_curve:
        eq = float(pt["equity"])
        if eq > peak: peak = eq
        if peak > 0:
            dd = (peak - eq) / peak
            if dd > mdd: mdd = dd

    fe = float(equity_curve[-1]["equity"]) if equity_curve else float(initial)
    return {
        "win_rate":      round(len(wins)/len(trades)*100, 2),
        "profit_factor": round(float(gw/gl) if gl>0 else 999.0, 3),
        "max_drawdown":  round(mdd*100, 3),
        "sharpe_ratio":  round(sharpe, 3),
        "gross_win":     round(float(gw), 2),
        "gross_loss":    round(float(gl), 2),
        "total_trades":  len(trades),
        "wins":          len(wins),
        "losses":        len(losses),
        "current_equity":round(fe, 2),
        "total_pnl_pct": round((fe-initial)/initial*100, 3),
        "total_pnl_abs": round(fe-initial, 2),
    }


def build_payload():
    global _cache, _last_refresh
    if not _build_lock.acquire(blocking=False):
        print("[BSM] Build already running, skipping.", flush=True)
        return
    try:
        print(f"[{datetime.now(timezone.utc):%H:%M:%S}Z] Building payload…", flush=True)
        result = {}

        for coin, ticker in SYMBOLS.items():
            print(f"  [{coin}] Fetching {ticker}…", flush=True)
            try:
                df   = fetch_ohlcv(ticker)
                df   = compute_volatility(df)
                # FIX: each coin gets INITIAL_CAPITAL (not half) — they're independent strategies
                bt   = run_backtest(df, coin, INITIAL_CAPITAL)
                live = fetch_live_quote(ticker)

                last = df.iloc[-1]
                edge = float(last["iv_hv_spread"])
                signal = ("SHORT" if edge >  VOL_THRESHOLD else
                          "LONG"  if edge < -VOL_THRESHOLD else "NEUTRAL")

                chart_rows = []
                for idx, row in df.tail(200).iterrows():
                    chart_rows.append({
                        "ts":     idx.isoformat(),
                        "open":   round(float(row["open"]),          4),
                        "high":   round(float(row["high"]),          4),
                        "low":    round(float(row["low"]),           4),
                        "close":  round(float(row["close"]),         4),
                        "volume": round(float(row["volume"]),        2),
                        "hv":     round(float(row["hv"]),            4),  # in %
                        "iv":     round(float(row["iv_proxy"]),      4),  # in %
                        "spread": round(float(row["iv_hv_spread"]),  4),  # in %
                    })

                step = max(1, len(df) // 600)
                spread_series = [
                    {"ts": idx.isoformat(),
                     "hv": round(float(row["hv"]), 4),
                     "iv": round(float(row["iv_proxy"]), 4),
                     "spread": round(float(row["iv_hv_spread"]), 4)}
                    for idx, row in df.iloc[::step].iterrows()
                ]

                # FIX: hv_20/iv_proxy already in % — no extra multiplication needed
                summary = {
                    "price":      live.get("price", 0),
                    "change_24h": live.get("change_pct", 0),
                    "high_24h":   live.get("day_high", 0),
                    "low_24h":    live.get("day_low", 0),
                    "market_cap": live.get("market_cap", 0),
                    "avg_volume": live.get("volume", 0),
                    "hv_20":      round(float(last["hv"]), 4),        # already %
                    "iv_proxy":   round(float(last["iv_proxy"]), 4),  # already %
                    "edge":       round(edge, 4),
                    "signal":     signal,
                }

                print(f"  [{coin}] OK — {len(bt['trades'])} trades  "
                      f"equity=${bt['final_equity']:.2f}  signal={signal}", flush=True)

                result[coin] = {
                    "ohlcv":         chart_rows,
                    "spread_series": spread_series,
                    "vol_analytics": spread_series,  # alias for analytics tab
                    "trades":        bt["trades"],
                    "equity_curve":  bt["equity_curve"],
                    "final_equity":  bt["final_equity"],
                    "summary":       summary,
                }
            except Exception as e:
                print(f"  [{coin}] ERROR: {e}", flush=True)
                result[coin] = {
                    "ohlcv":[], "spread_series":[], "vol_analytics":[],
                    "trades":[], "equity_curve":[], "final_equity": INITIAL_CAPITAL,
                    "summary": {"price":0,"change_24h":0,"high_24h":0,"low_24h":0,
                                "market_cap":0,"avg_volume":0,"hv_20":0,
                                "iv_proxy":0,"edge":0,"signal":"NEUTRAL"},
                    "error": str(e),
                }

        # Combined equity curve — average of both (both start at INITIAL_CAPITAL)
        eq_map = {}
        for coin in ("BTC", "ETH"):
            for pt in result[coin].get("equity_curve", []):
                eq_map.setdefault(pt["ts"], {})[coin] = pt["equity"]

        lb = INITIAL_CAPITAL
        le = INITIAL_CAPITAL
        combined_curve = []
        for ts in sorted(eq_map):
            if "BTC" in eq_map[ts]: lb = eq_map[ts]["BTC"]
            if "ETH" in eq_map[ts]: le = eq_map[ts]["ETH"]
            combined_curve.append({
                "ts":     ts,
                "equity": round((lb + le) / 2, 4),   # avg so combined stays at $1000 scale
                "btc":    round(lb, 4),
                "eth":    round(le, 4),
            })

        all_trades = (result.get("BTC",{}).get("trades",[]) +
                      result.get("ETH",{}).get("trades",[]))
        all_trades.sort(key=lambda t: t.get("exit_ts",""), reverse=True)
        metrics = calc_metrics(all_trades, combined_curve, INITIAL_CAPITAL)

        result["combined"] = {
            "equity_curve": combined_curve,
            "metrics":      metrics,
            "trades":       all_trades,   # FIX: key is "trades" to match frontend
            "all_trades":   all_trades,   # keep both for safety
        }
        result["open_positions"] = []
        result["refreshed_at"]   = datetime.now(timezone.utc).isoformat()

        with _cache_lock:
            _cache        = result
            _last_refresh = time.time()

        print(f"[{datetime.now(timezone.utc):%H:%M:%S}Z] Cache ready ✓  "
              f"trades={metrics['total_trades']}  "
              f"winrate={metrics['win_rate']}%", flush=True)
    finally:
        _build_lock.release()


def get_cached():
    # FIX: check cache WITHOUT holding lock, then build if needed, then return
    with _cache_lock:
        is_empty = not _cache
        is_stale = (time.time() - _last_refresh) > CACHE_TTL
    if is_empty or is_stale:
        build_payload()
    with _cache_lock:
        return dict(_cache)


def _bg():
    while True:
        time.sleep(CACHE_TTL)
        try: build_payload()
        except Exception as e: print(f"BG error: {e}", flush=True)

threading.Thread(target=_bg, daemon=True).start()


@app.route("/")
def index(): return send_from_directory(".", "index.html")

@app.route("/api/all")
def api_all(): return jsonify(get_cached())

@app.route("/api/live")
def api_live():
    quotes = {c: fetch_live_quote(t) for c, t in SYMBOLS.items()}
    return jsonify({"quotes": quotes, "ts": datetime.now(timezone.utc).isoformat()})

@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    threading.Thread(target=build_payload, daemon=True).start()
    return jsonify({"status": "refresh_started"})

@app.route("/api/status")
def api_status():
    with _cache_lock:
        age    = round(time.time() - _last_refresh, 1) if _last_refresh else 0
        ref_at = _cache.get("refreshed_at", "never") if _cache else "never"
    return jsonify({"cache_age_sec": age, "refreshed_at": ref_at, "cached": bool(_cache)})


if __name__ == "__main__":
    print("="*55)
    print("  BSM Vol-Arb Terminal")
    print("  Open: http://localhost:8000")
    print("  DO NOT open index.html directly!")
    print("="*55)
    build_payload()
    app.run(debug=False, port=8000, threaded=True, host="0.0.0.0")
