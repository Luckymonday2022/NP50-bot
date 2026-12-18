import os
import json
import math
import time
from datetime import date, datetime, time as dtime, timedelta
import requests
import numpy as np
import pandas as pd
from scipy.stats import norm
from SmartApi import SmartConnect
import pyotp

# ==================== कॉन्फ़िग ====================
CAPITAL = 25000.0
RISK_PER_TRADE = 500.0
DAILY_LOSS_LIMIT = 1000.0
MAX_TRADES_PER_DAY = 3
MAX_CONSECUTIVE_LOSSES = 2
LOT_SIZE = 65
FAST_EMA, SLOW_EMA = 9, 21
RSI_PERIOD, ADX_PERIOD, ATR_PERIOD = 14, 14, 14
ENTRY_START = dtime(9, 30)
ENTRY_END = dtime(14, 45)
SQUARE_OFF = dtime(15, 15)
DELTA_LOW, DELTA_HIGH = 0.45, 0.65
TRADES_FILE = "trades.json"
SPREAD_FILTER_ENABLED = False

# ==================== इंडिकेटर ====================
def ema(s, p):
    return s.ewm(span=p, adjust=False).mean()

def rsi(s, p=14):
    d = s.diff()
    g = d.clip(lower=0).rolling(p).mean()
    l = (-d.clip(upper=0)).rolling(p).mean()
    rs = g / l.replace(0, np.nan)
    return 100 - (100 / (1 + rs))

def adx(df, p=14):
    h, l, c = df["high"], df["low"], df["close"]
    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(p).mean()
    pdi = 100 * pd.Series(pdm, index=df.index).rolling(p).mean() / atr
    ndi = 100 * pd.Series(ndm, index=df.index).rolling(p).mean() / atr
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return dx.rolling(p).mean()

def atr(df, p=14):
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.rolling(p).mean()

# ==================== SmartAPI ====================
def angel_session():
    api_key = os.environ["ANGEL_API_KEY"].strip()
    client_code = os.environ["ANGEL_CLIENT_CODE"].strip()
    pin = os.environ["ANGEL_PIN"].strip()
    totp_secret = os.environ["ANGEL_TOTP_SECRET"].strip()
    obj = SmartConnect(api_key=api_key)
    totp = pyotp.TOTP(totp_secret).now()
    data = obj.generateSession(client_code, pin, totp)
    if not data.get("status"):
        raise Exception(f"लॉगिन विफल: {data}")
    return obj, data["data"]["jwtToken"], api_key

def get_candles(obj, exchange, token, interval, days=3):
    to_date = datetime.now()
    from_date = to_date - timedelta(days=days)
    r = obj.getCandleData({
        "exchange": exchange, "symboltoken": token, "interval": interval,
        "fromdate": from_date.strftime("%Y-%m-%d %H:%M"),
        "todate": to_date.strftime("%Y-%m-%d %H:%M"),
    })
    if not (r.get("status") and r.get("data")):
        return None
    df = pd.DataFrame(r["data"], columns=["time", "open", "high", "low", "close", "volume"])
    for col in ["close", "high", "low", "volume"]:
        df[col] = df[col].astype(float)
    return df

def nearest_futures_token():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    scrip = requests.get(url, timeout=30).json()
    today = datetime.now()
    cands = []
    for s in scrip:
        if s.get("name") == "NIFTY" and s.get("exch_seg") == "NFO" and s.get("instrumenttype") == "FUTIDX":
            try:
                exp = datetime.strptime(s.get("expiry", ""), "%d%b%Y")
                if exp >= today:
                    cands.append((exp, s))
            except Exception:
                pass
    cands.sort(key=lambda x: x[0])
    return cands[0][1] if cands else None

def get_greeks(auth_token, api_key, expiry_str):
    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/marketData/v1/optionGreek"
    token = auth_token.replace("Bearer ", "").strip()
    headers = {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json", "X-UserType": "USER", "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00", "X-PrivateKey": api_key,
    }
    try:
        r = requests.post(url, json={"name": "NIFTY", "expirydate": expiry_str}, headers=headers, timeout=30)
        return r.json()
    except Exception:
        return {"status": False, "data": []}

def nearest_weekly_expiry():
    today = datetime.now()
    days_ahead = (1 - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return (today + timedelta(days=days_ahead)).strftime("%d%b%Y").upper()

# ==================== ट्रेड फ़ाइल ====================
def load_trades():
    if not os.path.exists(TRADES_FILE):
        return {"date": str(date.today()), "trades": [], "open": None,
                "daily_pnl": 0.0, "trades_today": 0, "consecutive_losses": 0, "scan_log": []}
    with open(TRADES_FILE, "r") as f:
        data = json.load(f)
    if data.get("date") != str(date.today()):
        data = {"date": str(date.today()), "trades": [], "open": None,
                "daily_pnl": 0.0, "trades_today": 0, "consecutive_losses": 0,
                "scan_log": data.get("scan_log", [])}
    if "scan_log" not in data:
        data["scan_log"] = []
    return data

def save_trades(data):
    with open(TRADES_FILE, "w") as f:
        json.dump(data, f, indent=2)

# ==================== साझा जोखिम जाँच ====================
def can_take_trade(data):
    if data["daily_pnl"] <= -DAILY_LOSS_LIMIT:
        return False, "दैनिक हानि सीमा पार"
    if data["consecutive_losses"] >= MAX_CONSECUTIVE_LOSSES:
        return False, "लगातार हानि सीमा पार"
    if data["trades_today"] >= MAX_TRADES_PER_DAY:
        return False, "दैनिक ट्रेड सीमा पूरी"
    if data.get("open"):
        return False, "पहले से एक पोजीशन खुली है"
    return True, "तैयार"

# ==================== EMA Crossover लॉजिक ====================
def ema_crossover_check(obj, auth_token, api_key, data):
    df5 = get_candles(obj, "NSE", "99926000", "FIVE_MINUTE")
    time.sleep(1)
    df15 = get_candles(obj, "NSE", "99926000", "FIFTEEN_MINUTE")
    time.sleep(1)
    fut = nearest_futures_token()
    if df5 is None or df15 is None or fut is None:
        return None, "5m/15m कैंडल या Futures अनुपलब्ध"
    dff = get_candles(obj, "NFO", fut["token"], "FIVE_MINUTE")
    time.sleep(1)
    if dff is None:
        return None, "Futures कैंडल अनुपलब्ध"

    df5 = df5.copy(); df5["ema9"] = ema(df5["close"], FAST_EMA); df5["ema21"] = ema(df5["close"], SLOW_EMA)
    df5["rsi"] = rsi(df5["close"], RSI_PERIOD); df5["adx"] = adx(df5, ADX_PERIOD)
    df15 = df15.copy(); df15["ema9"] = ema(df15["close"], FAST_EMA); df15["ema21"] = ema(df15["close"], SLOW_EMA)
    c5 = df5.iloc[:-1]; c15 = df15.iloc[:-1]
    if len(c5) < 3 or len(c15) < 2: return None, "इतिहास अपर्याप्त"
    last, prev, t15 = c5.iloc[-1], c5.iloc[-2], c15.iloc[-1]

    dff = dff.iloc[:-1].copy()
    if len(dff) < 20: return None, "Futures इतिहास अपर्याप्त"
    dff["tp"] = (dff["high"] + dff["low"] + dff["close"]) / 3
    dff["vwap"] = (dff["tp"] * dff["volume"]).cumsum() / dff["volume"].cumsum().replace(0, np.nan)
    vwap_last = dff["vwap"].iloc[-1]
    vol_avg20 = dff["volume"].iloc[-21:-1].mean()
    vol_ok = dff["volume"].iloc[-1] > vol_avg20
    fut_price = dff["close"].iloc[-1]

    bull_cross = (prev["ema9"] <= prev["ema21"]) and (last["ema9"] > last["ema21"])
    bear_cross = (prev["ema9"] >= prev["ema21"]) and (last["ema9"] < last["ema21"])

    expiry_str = nearest_weekly_expiry()
    greeks = get_greeks(auth_token, api_key, expiry_str)
    g_data = greeks.get("data", []) if greeks.get("status") else []

    def find_delta_ok(side):
        for g in g_data:
            d = float(g.get("delta", 0) or 0)
            if side == "CE" and DELTA_LOW <= d <= DELTA_HIGH: return g
            if side == "PE" and -DELTA_HIGH <= d <= -DELTA_LOW: return g
        return None

    if (bull_cross and t15["ema9"] > t15["ema21"] and last["close"] > max(last["ema9"], last["ema21"])
        and 55 <= last["rsi"] <= 70 and fut_price > vwap_last and vol_ok and last["adx"] > 25):
        g = find_delta_ok("CE")
        if g: return {"side": "CE", "strike": g.get("strikePrice"), "entry": float(g.get("ltp", 0) or 0), "expiry": expiry_str}, "तेजी सिग्नल"
        return None, "तेजी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    if (bear_cross and t15["ema9"] < t15["ema21"] and last["close"] < min(last["ema9"], last["ema21"])
        and 30 <= last["rsi"] <= 45 and fut_price < vwap_last and vol_ok and last["adx"] > 25):
        g = find_delta_ok("PE")
        if g: return {"side": "PE", "strike": g.get("strikePrice"), "entry": float(g.get("ltp", 0) or 0), "expiry": expiry_str}, "मंदी सिग्नल"
        return None, "मंदी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    return None, "कोई मान्य सिग्नल नहीं"

# ==================== VWAP Pullback लॉजिक ====================
def vwap_pullback_check(obj, auth_token, api_key, data):
    df5_spot = get_candles(obj, "NSE", "99926000", "FIVE_MINUTE")
    time.sleep(1)
    df15_spot = get_candles(obj, "NSE", "99926000", "FIFTEEN_MINUTE")
    time.sleep(1)
    fut = nearest_futures_token()
    if df5_spot is None or df15_spot is None or fut is None:
        return None, "5m/15m कैंडल या Futures अनुपलब्ध"
    dff = get_candles(obj, "NFO", fut["token"], "FIVE_MINUTE")
    time.sleep(1)
    if dff is None:
        return None, "Futures कैंडल अनुपलब्ध"

    today_str = date.today().strftime("%Y-%m-%d")
    dff["time"] = dff["time"].astype(str)
    dff_today = dff[dff["time"].str.startswith(today_str)].copy()
    if len(dff_today) < 10:
        return None, "आज का Futures डेटा अपर्याप्त"

    dff_today["tp"] = (dff_today["high"] + dff_today["low"] + dff_today["close"]) / 3
    dff_today["vwap"] = (dff_today["tp"] * dff_today["volume"]).cumsum() / dff_today["volume"].cumsum().replace(0, np.nan)
    dff_today["atr"] = atr(dff_today, ATR_PERIOD)
    dff_today["rsi"] = rsi(dff_today["close"], RSI_PERIOD)
    dff_today["adx"] = adx(dff_today, ADX_PERIOD)

    df15_spot = df15_spot.copy(); df15_spot["ema9"] = ema(df15_spot["close"], FAST_EMA); df15_spot["ema21"] = ema(df15_spot["close"], SLOW_EMA)
    df5_spot = df5_spot.copy(); df5_spot["ema9"] = ema(df5_spot["close"], FAST_EMA); df5_spot["ema21"] = ema(df5_spot["close"], SLOW_EMA)

    c5 = df5_spot.iloc[:-1]; c15 = df15_spot.iloc[:-1]
    if len(c5) < 5 or len(c15) < 2: return None, "Spot इतिहास अपर्याप्त"
    last_spot, t15_spot = c5.iloc[-1], c15.iloc[-1]

    dff_c = dff_today.iloc[:-1].copy()
    if len(dff_c) < 20: return None, "Futures इतिहास अपर्याप्त"
    last = dff_c.iloc[-1]
    vwap_now = dff_c["vwap"].iloc[-1]
    atr_now = dff_c["atr"].iloc[-1]
    if pd.isna(vwap_now) or pd.isna(atr_now) or atr_now <= 0: return None, "VWAP/ATR अपर्याप्त"

    vwap_5_ago = dff_c["vwap"].iloc[-6] if len(dff_c) >= 6 else vwap_now
    vwap_slope = vwap_now - vwap_5_ago

    vol_avg20 = dff_c["volume"].iloc[-21:-1].mean()
    vol_ok = last["volume"] > vol_avg20

    trend_bull = t15_spot["ema9"] > t15_spot["ema21"]
    trend_bear = t15_spot["ema9"] < t15_spot["ema21"]
    ema5_bull = last_spot["ema9"] > last_spot["ema21"]
    ema5_bear = last_spot["ema9"] < last_spot["ema21"]
    fut_price = last["close"]

    pullback_zone = 0.25 * atr_now
    recent3 = dff_c.iloc[-4:-1]

    def near_vwap_bull(candle):
        return (candle["low"] - vwap_now) <= pullback_zone and (candle["low"] - vwap_now) >= -pullback_zone * 2
    def near_vwap_bear(candle):
        return (vwap_now - candle["high"]) <= pullback_zone and (vwap_now - candle["high"]) >= -pullback_zone * 2

    def is_bullish_rejection(candle):
        body = abs(candle["close"] - candle["open"])
        if body == 0: body = 0.01
        lower_wick = min(candle["open"], candle["close"]) - candle["low"]
        return lower_wick / body >= 1.5 and candle["close"] >= candle["open"]

    def is_bearish_rejection(candle):
        body = abs(candle["close"] - candle["open"])
        if body == 0: body = 0.01
        upper_wick = candle["high"] - max(candle["open"], candle["close"])
        return upper_wick / body >= 1.5 and candle["close"] <= candle["open"]

    bull_pullback = any(near_vwap_bull(c) for _, c in recent3.iterrows())
    bull_rejection = any(is_bullish_rejection(c) for _, c in recent3.iterrows())
    trigger_bull = (last["close"] > last["open"]) and (last["close"] > dff_c.iloc[-2]["high"])

    bear_pullback = any(near_vwap_bear(c) for _, c in recent3.iterrows())
    bear_rejection = any(is_bearish_rejection(c) for _, c in recent3.iterrows())
    trigger_bear = (last["close"] < last["open"]) and (last["close"] < dff_c.iloc[-2]["low"])

    expiry_str = nearest_weekly_expiry()
    greeks = get_greeks(auth_token, api_key, expiry_str)
    g_data = greeks.get("data", []) if greeks.get("status") else []

    def find_delta_ok(side):
        for g in g_data:
            d = float(g.get("delta", 0) or 0)
            if side == "CE" and DELTA_LOW <= d <= DELTA_HIGH: return g
            if side == "PE" and -DELTA_HIGH <= d <= -DELTA_LOW: return g
        return None

    if (trend_bull and ema5_bull and fut_price > vwap_now and vwap_slope > 0
        and bull_pullback and bull_rejection and trigger_bull
        and 50 <= last["rsi"] <= 70 and last["adx"] > 20 and vol_ok):
        g = find_delta_ok("CE")
        if g:
            return {"side": "CE", "strike": g.get("strikePrice"), "entry": float(g.get("ltp", 0) or 0), "expiry": expiry_str}, "VWAP तेजी सिग्नल"
        return None, "VWAP तेजी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    if (trend_bear and ema5_bear and fut_price < vwap_now and vwap_slope < 0
        and bear_pullback and bear_rejection and trigger_bear
        and 30 <= last["rsi"] <= 50 and last["adx"] > 20 and vol_ok):
        g = find_delta_ok("PE")
        if g:
            return {"side": "PE", "strike": g.get("strikePrice"), "entry": float(g.get("ltp", 0) or 0), "expiry": expiry_str}, "VWAP मंदी सिग्नल"
        return None, "VWAP मंदी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    return None, "कोई मान्य VWAP पुलबैक सिग्नल नहीं"

# ==================== ट्रेड खोलें ====================
def open_paper_trade(data, strategy, sig):
    entry = sig["entry"]
    stop = entry * 0.70
    target = entry * 1.60
    risk_amt = (entry - stop) * LOT_SIZE
    if risk_amt > RISK_PER_TRADE:
        return False, f"जोखिम ₹{risk_amt:.0f} > ₹{RISK_PER_TRADE:.0f}—ट्रेड छोड़ा"

    data["open"] = {
        "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "Strategy": strategy,
        "Side": sig["side"],
        "Strike": sig["strike"],
        "Expiry": sig["expiry"],
        "Entry": entry,
        "Stop": stop,
        "Target": target,
        "Current": entry,
        "PnL": 0.0,
        "Status": "OPEN"
    }
    data["trades_today"] += 1
    return True, "पेपर ट्रेड खुला"

# ==================== मुख्य स्कैन ====================
def main():
    now_t = datetime.now().time()
    data = load_trades()

    # स्कैन लॉग (अंतिम 50)
    data["scan_log"].append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    data["scan_log"] = data["scan_log"][-50:]
    save_trades(data)

    # 3:15 PM के बाद बंद
    if now_t > SQUARE_OFF:
        if data.get("open"):
            data["open"]["Status"] = "CLOSED (TIME)"
            data["open"]["PnL"] = data["open"].get("PnL", 0.0)
            data["trades"].append(data["open"])
            data["open"] = None
            save_trades(data)
        print("सत्र समाप्त (3:15 PM के बाद)।")
        return

    # 2:45 के बाद नई एंट्री नहीं
    if now_t > ENTRY_END and not data.get("open"):
        print("2:45 PM के बाद नई एंट्री नहीं।")
        return

    # 9:30 से पहले कुछ नहीं
    if now_t < ENTRY_START:
        print("9:30 AM से पहले, इंतज़ार।")
        return

    # साझा जोखिम जाँच
    ok, msg = can_take_trade(data)
    if not ok:
        print(f"नई एंट्री नहीं: {msg}")
        return

    try:
        obj, auth_token, api_key = angel_session()

        # खुला ट्रेड अपडेट
        if data.get("open"):
            strat = data["open"].get("Strategy", "EMA Crossover")
            if strat == "EMA Crossover":
                _, _ = ema_crossover_check(obj, auth_token, api_key, data)
            else:
                _, _ = vwap_pullback_check(obj, auth_token, api_key, data)
            # (सरलता हेतु प्राइस अपडेट का लॉजिक नीचे अलग से नहीं जोड़ा गया)
            save_trades(data)
            print("खुला ट्रेड अपडेट।")
            return

        # पहले EMA Crossover
        sig, reason = ema_crossover_check(obj, auth_token, api_key, data)
        if sig:
            ok2, msg2 = open_paper_trade(data, "EMA Crossover", sig)
            save_trades(data)
            print(f"EMA Crossover: {msg2} @ ₹{sig['entry']}")
            return

        # फिर VWAP Pullback
        sig, reason = vwap_pullback_check(obj, auth_token, api_key, data)
        if sig:
            ok2, msg2 = open_paper_trade(data, "VWAP Pullback", sig)
            save_trades(data)
            print(f"VWAP Pullback: {msg2} @ ₹{sig['entry']}")
            return

        print("स्कैन पूरा, कोई मान्य सिग्नल नहीं।")

    except Exception as e:
        print(f"स्कैन त्रुटि: {e}")

if __name__ == "__main__":
    main()
