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
RSI_PERIOD, ADX_PERIOD = 14, 14
ENTRY_START = dtime(9, 30)
ENTRY_END = dtime(14, 45)
SQUARE_OFF = dtime(15, 15)
DELTA_LOW, DELTA_HIGH = 0.45, 0.65
TRADES_FILE = "trades.json"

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

# ==================== ट्रेड फ़ाइल प्रबंधन ====================
def load_trades():
    if not os.path.exists(TRADES_FILE):
        return {"date": str(date.today()), "trades": [], "open": None,
                "daily_pnl": 0.0, "trades_today": 0, "consecutive_losses": 0, "scan_log": []}
    with open(TRADES_FILE, "r") as f:
        data = json.load(f)
    if data.get("date") != str(date.today()):
        data = {"date": str(date.today()), "trades": [], "open": None,
                "daily_pnl": 0.0, "trades_today": 0, "consecutive_losses": 0, "scan_log": data.get("scan_log", [])}
    if "scan_log" not in data:
        data["scan_log"] = []
    return data

def save_trades(data):
    with open(TRADES_FILE, "w") as f:
        json.dump(data, f, indent=2)

# ==================== मुख्य स्कैन ====================
def main():
    now_t = datetime.now().time()
    data = load_trades()

    # हर स्कैन का समय लॉग करें (अंतिम 50)
    data["scan_log"].append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    data["scan_log"] = data["scan_log"][-50:]
    save_trades(data)

    # 3:15 PM के बाद सब बंद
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

    # दैनिक जोखिम सीमा जाँच
    if data["daily_pnl"] <= -DAILY_LOSS_LIMIT or data["consecutive_losses"] >= MAX_CONSECUTIVE_LOSSES:
        print("दैनिक हानि/लगातार हानि सीमा पार—नई एंट्री नहीं।")
        return

    try:
        obj, auth_token, api_key = angel_session()
        df5 = get_candles(obj, "NSE", "99926000", "FIVE_MINUTE")
        time.sleep(1)
        df15 = get_candles(obj, "NSE", "99926000", "FIFTEEN_MINUTE")
        time.sleep(1)
        fut = nearest_futures_token()
        if df5 is None or df15 is None or fut is None:
            print("5m/15m कैंडल या Futures उपलब्ध नहीं।")
            return
        dff = get_candles(obj, "NFO", fut["token"], "FIVE_MINUTE")
        time.sleep(1)
        if dff is None:
            print("Futures कैंडल उपलब्ध नहीं।")
            return

        df5 = df5.copy()
        df5["ema9"] = ema(df5["close"], FAST_EMA)
        df5["ema21"] = ema(df5["close"], SLOW_EMA)
        df5["rsi"] = rsi(df5["close"], RSI_PERIOD)
        df5["adx"] = adx(df5, ADX_PERIOD)

        df15 = df15.copy()
        df15["ema9"] = ema(df15["close"], FAST_EMA)
        df15["ema21"] = ema(df15["close"], SLOW_EMA)

        c5 = df5.iloc[:-1]
        c15 = df15.iloc[:-1]
        if len(c5) < 3 or len(c15) < 2:
            print("इतिहास अपर्याप्त।")
            return

        last, prev, t15 = c5.iloc[-1], c5.iloc[-2], c15.iloc[-1]

        dff = dff.iloc[:-1].copy()
        if len(dff) < 20:
            print("Futures इतिहास अपर्याप्त।")
            return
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
                if side == "CE" and DELTA_LOW <= d <= DELTA_HIGH:
                    return g
                if side == "PE" and -DELTA_HIGH <= d <= -DELTA_LOW:
                    return g
            return None

        # खुला ट्रेड अपडेट
        if data.get("open"):
            g_cur = find_delta_ok(data["open"]["Side"])
            if g_cur:
                new_price = float(g_cur.get("ltp", 0) or 0)
                if new_price > 0:
                    data["open"]["Current"] = new_price
                    data["open"]["PnL"] = (new_price - data["open"]["Entry"]) * LOT_SIZE
                    risk = data["open"]["Entry"] - data["open"]["Stop"]
                    if new_price >= data["open"]["Entry"] + risk:
                        data["open"]["Stop"] = data["open"]["Entry"]
                    if new_price <= data["open"]["Stop"]:
                        data["open"]["Status"] = "CLOSED (SL)"
                        data["trades"].append(data["open"])
                        data["daily_pnl"] += data["open"]["PnL"]
                        data["consecutive_losses"] = data["consecutive_losses"] + 1 if data["open"]["PnL"] < 0 else 0
                        data["open"] = None
                    elif new_price >= data["open"]["Target"]:
                        data["open"]["Status"] = "CLOSED (TARGET)"
                        data["trades"].append(data["open"])
                        data["daily_pnl"] += data["open"]["PnL"]
                        data["consecutive_losses"] = 0
                        data["open"] = None
            save_trades(data)
            print("खुला ट्रेड अपडेट किया गया।")
            return

        # नया ट्रेड
        if data["trades_today"] >= MAX_TRADES_PER_DAY:
            print("दैनिक ट्रेड सीमा पूरी।")
            return

        if (bull_cross and t15["ema9"] > t15["ema21"]
                and last["close"] > max(last["ema9"], last["ema21"])
                and 55 <= last["rsi"] <= 70
                and fut_price > vwap_last and vol_ok and last["adx"] > 25):
            g = find_delta_ok("CE")
            if g:
                entry = float(g.get("ltp", 0) or 0)
                if entry > 0:
                    stop = entry * 0.70
                    target = entry * 1.60
                    risk_amt = (entry - stop) * LOT_SIZE
                    if risk_amt <= RISK_PER_TRADE:
                        data["open"] = {
                            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                            "Side": "CE", "Strike": g.get("strikePrice", "N/A"),
                            "Expiry": expiry_str, "Entry": entry, "Stop": stop,
                            "Target": target, "Current": entry, "PnL": 0.0,
                            "Status": "OPEN"
                        }
                        data["trades_today"] += 1
                        save_trades(data)
                        print(f"नया CE ट्रेड खुला @ ₹{entry}")
                        return
                    else:
                        print(f"जोखिम ₹{risk_amt:.0f} > ₹{RISK_PER_TRADE:.0f}—ट्रेड छोड़ा।")
                        return

        if (bear_cross and t15["ema9"] < t15["ema21"]
                and last["close"] < min(last["ema9"], last["ema21"])
                and 30 <= last["rsi"] <= 45
                and fut_price < vwap_last and vol_ok and last["adx"] > 25):
            g = find_delta_ok("PE")
            if g:
                entry = float(g.get("ltp", 0) or 0)
                if entry > 0:
                    stop = entry * 0.70
                    target = entry * 1.60
                    risk_amt = (entry - stop) * LOT_SIZE
                    if risk_amt <= RISK_PER_TRADE:
                        data["open"] = {
                            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                            "Side": "PE", "Strike": g.get("strikePrice", "N/A"),
                            "Expiry": expiry_str, "Entry": entry, "Stop": stop,
                            "Target": target, "Current": entry, "PnL": 0.0,
                            "Status": "OPEN"
                        }
                        data["trades_today"] += 1
                        save_trades(data)
                        print(f"नया PE ट्रेड खुला @ ₹{entry}")
                        return
                    else:
                        print(f"जोखिम ₹{risk_amt:.0f} > ₹{RISK_PER_TRADE:.0f}—ट्रेड छोड़ा।")
                        return

        print("स्कैन पूरा, कोई मान्य सिग्नल नहीं।")

    except Exception as e:
        print(f"स्कैन त्रुटि: {e}")

if __name__ == "__main__":
    main()
