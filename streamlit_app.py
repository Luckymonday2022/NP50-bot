import streamlit as st
from datetime import date, datetime, time, timedelta
from nse import NSE
from SmartApi import SmartConnect
import pyotp
import pandas as pd
import math, requests, time as pytime
import numpy as np
from scipy.stats import norm

# ==================== कॉन्फ़िग ====================
CAPITAL = 25000.0
RISK_PER_TRADE = 500.0
DAILY_LOSS_LIMIT = 1000.0
MAX_TRADES_PER_DAY = 3
MAX_CONSECUTIVE_LOSSES = 2
MIN_RR = 2.0
MAX_OPEN_POSITIONS = 1
LOT_SIZE = 65
FAST_EMA, SLOW_EMA = 9, 21
RSI_PERIOD, ADX_PERIOD = 14, 14
ENTRY_START, ENTRY_END, SQUARE_OFF = time(9,30), time(14,45), time(15,15)
DELTA_LOW, DELTA_HIGH = 0.45, 0.65
MAX_SPREAD_PCT = 0.01
LIVE_TRADING_ENABLED = False
CACHE_TTL = 120

TRADES_JSON_URL = "https://raw.githubusercontent.com/luckymonday2022/NP50-bot/main/trades.json"

# ==================== सर्किट ब्रेकर ====================
class TradeCircuitBreaker:
    SOFT_LIMIT, HARD_LIMIT, MAX_TRADES_PER_DAY = -1500.0, -1800.0, 1
    def __init__(self):
        self.current_date = date.today(); self.daily_pnl = 0.0; self.trade_count = 0
        self.hard_stopped = False; self.soft_warned = False
    def reset_if_new_day(self):
        if date.today() != self.current_date:
            self.current_date = date.today(); self.daily_pnl = 0.0; self.trade_count = 0
            self.hard_stopped = False; self.soft_warned = False
    def update_pnl(self, pnl):
        self.reset_if_new_day(); self.daily_pnl = pnl
        if self.daily_pnl <= self.SOFT_LIMIT: self.soft_warned = True
        if self.daily_pnl <= self.HARD_LIMIT: self.hard_stopped = True
    def can_place_new_order(self):
        self.reset_if_new_day()
        return not (self.hard_stopped or self.trade_count >= self.MAX_TRADES_PER_DAY)
    def record_trade(self): self.trade_count += 1

# ==================== EMA पेपर ट्रेड रनर ====================
class EmaPaperRunner:
    def __init__(self):
        self.current_date = date.today()
        self.trades = []
        self.open_trade = None
        self.trades_today = 0
        self.consecutive_losses = 0
        self.daily_pnl = 0.0
        self.hard_stopped = False

    def reset_if_new_day(self):
        if date.today() != self.current_date:
            self.current_date = date.today()
            self.trades_today = 0
            self.daily_pnl = 0.0
            self.consecutive_losses = 0
            self.hard_stopped = False

    def can_open(self):
        self.reset_if_new_day()
        if self.hard_stopped: return False, "दैनिक हानि/लगातार हानि सीमा पार"
        if self.open_trade: return False, "पहले से एक पोजीशन खुली है"
        if self.trades_today >= MAX_TRADES_PER_DAY: return False, "दैनिक ट्रेड सीमा पूरी"
        if self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES: return False, "लगातार 2 हानि—आज बंद"
        return True, "तैयार"

    def open_trade_sim(self, side, strike, expiry, entry_price, stop_price, target_price):
        qty = LOT_SIZE
        risk_per_unit = entry_price - stop_price
        est_risk = risk_per_unit * qty
        if est_risk > RISK_PER_TRADE or est_risk > CAPITAL:
            return False, f"जोखिम ₹{est_risk:.0f} > ₹{RISK_PER_TRADE:.0f}—ट्रेड छोड़ा"
        self.open_trade = {
            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "Side": side, "Strike": strike, "Expiry": expiry,
            "Entry": entry_price, "Stop": stop_price, "Target": target_price,
            "Qty": qty, "Current": entry_price,
            "PnL": 0.0, "Status": "OPEN", "1R_done": False
        }
        self.trades_today += 1
        return True, "पेपर ट्रेड खुला"

    def update_price(self, new_price):
        t = self.open_trade
        if not t: return
        t["Current"] = new_price
        t["PnL"] = (new_price - t["Entry"]) * t["Qty"]
        risk = t["Entry"] - t["Stop"]
        if not t["1R_done"] and new_price >= t["Entry"] + risk:
            t["Stop"] = t["Entry"]
            t["1R_done"] = True
        if new_price > t["Entry"]:
            t["Stop"] = max(t["Stop"], new_price - risk)
        if new_price <= t["Stop"]:
            t["Status"] = "CLOSED (SL)"
            self._close(t)
        elif new_price >= t["Target"]:
            t["Status"] = "CLOSED (TARGET)"
            self._close(t)

    def _close(self, t):
        self.trades.append(t)
        self.daily_pnl += t["PnL"]
        if t["PnL"] < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        if self.daily_pnl <= -DAILY_LOSS_LIMIT or self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
            self.hard_stopped = True
        self.open_trade = None

# ==================== तकनीकी इंडिकेटर ====================
def ema(s, p): return s.ewm(span=p, adjust=False).mean()
def rsi(s, p=14):
    d = s.diff(); g = d.clip(lower=0).rolling(p).mean(); l = (-d.clip(upper=0)).rolling(p).mean()
    rs = g / l.replace(0, np.nan); return 100 - (100 / (1 + rs))
def adx(df, p=14):
    h, l, c = df["high"], df["low"], df["close"]
    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(p).mean()
    pdi = 100 * pd.Series(pdm, index=df.index).rolling(p).mean() / atr
    ndi = 100 * pd.Series(ndm, index=df.index).rolling(p).mean() / atr
    dx = 100 * (pdi-ndi).abs() / (pdi+ndi).replace(0, np.nan)
    return dx.rolling(p).mean()

# ==================== कैश ====================
def cache_get(key):
    if "cache" not in st.session_state: st.session_state.cache = {}
    item = st.session_state.cache.get(key)
    if item and (pytime.time() - item["ts"] < CACHE_TTL): return item["data"]
    return None
def cache_set(key, data):
    if "cache" not in st.session_state: st.session_state.cache = {}
    st.session_state.cache[key] = {"ts": pytime.time(), "data": data}

# ==================== SmartAPI ====================
def angel_session():
    api_key = st.secrets["ANGEL_API_KEY"].strip()
    client_code = st.secrets["ANGEL_CLIENT_CODE"].strip()
    pin = st.secrets["ANGEL_PIN"].strip()
    totp_secret = st.secrets["ANGEL_TOTP_SECRET"].strip()
    obj = SmartConnect(api_key=api_key)
    totp = pyotp.TOTP(totp_secret).now()
    data = obj.generateSession(client_code, pin, totp)
    if not data.get("status"):
        raise Exception(f"लॉगिन विफल: {data}")
    return obj, data["data"]["jwtToken"], api_key

def get_candles(obj, exchange, token, interval, days=3):
    cache_key = f"candles_{exchange}_{token}_{interval}"
    cached = cache_get(cache_key)
    if cached is not None: return cached
    to_date = datetime.now(); from_date = to_date - timedelta(days=days)
    r = obj.getCandleData({
        "exchange": exchange, "symboltoken": token, "interval": interval,
        "fromdate": from_date.strftime("%Y-%m-%d %H:%M"),
        "todate": to_date.strftime("%Y-%m-%d %H:%M"),
    })
    if not (r.get("status") and r.get("data")): return None
    df = pd.DataFrame(r["data"], columns=["time","open","high","low","close","volume"])
    df["close"] = df["close"].astype(float); df["high"] = df["high"].astype(float)
    df["low"] = df["low"].astype(float); df["volume"] = df["volume"].astype(float)
    cache_set(cache_key, df)
    return df

def nearest_futures_token():
    cache_key = "futures_token"
    cached = cache_get(cache_key)
    if cached is not None: return cached
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    scrip = requests.get(url, timeout=30).json()
    today = datetime.now(); cands = []
    for s in scrip:
        if s.get("name") == "NIFTY" and s.get("exch_seg") == "NFO" and s.get("instrumenttype") == "FUTIDX":
            try:
                exp = datetime.strptime(s.get("expiry", ""), "%d%b%Y")
                if exp >= today: cands.append((exp, s))
            except Exception: pass
    cands.sort(key=lambda x: x[0])
    fut = cands[0][1] if cands else None
    if fut: cache_set(cache_key, fut)
    return fut

def get_greeks(auth_token, api_key, expiry_str):
    cache_key = f"greeks_{expiry_str}"
    cached = cache_get(cache_key)
    if cached is not None: return cached
    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/marketData/v1/optionGreek"
    token = auth_token.replace("Bearer ", "").strip()
    headers = {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json", "X-UserType": "USER", "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00", "X-PrivateKey": api_key,
    }
    r = requests.post(url, json={"name": "NIFTY", "expirydate": expiry_str}, headers=headers, timeout=30)
    data = r.json()
    cache_set(cache_key, data)
    return data

def nearest_weekly_expiry():
    today = datetime.now()
    days_ahead = (1 - today.weekday()) % 7
    if days_ahead == 0: days_ahead = 7
    return (today + timedelta(days=days_ahead)).strftime("%d%b%Y").upper()

# ==================== EMA स्कैन ====================
def ema_engine_scan(runner):
    now_t = datetime.now().time()
    if now_t < ENTRY_START: return "WAITING FOR MARKET", None, "9:30 AM से पहले"
    if now_t > SQUARE_OFF:
        if runner.open_trade:
            runner.update_price(runner.open_trade["Current"])
            runner.open_trade["Status"] = "CLOSED (TIME)"
            runner._close(runner.open_trade)
        return "STOPPED", None, "3:15 PM स्क्वेयर-ऑफ़"
    if now_t > ENTRY_END and not runner.open_trade:
        return "STOPPED", None, "2:45 PM के बाद नई एंट्री नहीं"

    obj, auth_token, api_key = angel_session()
    df5 = get_candles(obj, "NSE", "99926000", "FIVE_MINUTE")
    pytime.sleep(1)
    df15 = get_candles(obj, "NSE", "99926000", "FIFTEEN_MINUTE")
    pytime.sleep(1)
    fut = nearest_futures_token()
    if df5 is None or df15 is None or fut is None:
        return "ERROR", None, "5m/15m कैंडल या Futures अनुबंध उपलब्ध नहीं"
    dff = get_candles(obj, "NFO", fut["token"], "FIVE_MINUTE")
    pytime.sleep(1)
    if dff is None: return "ERROR", None, "Futures 5m कैंडल उपलब्ध नहीं"

    df5 = df5.copy(); df5["ema9"] = ema(df5["close"], FAST_EMA); df5["ema21"] = ema(df5["close"], SLOW_EMA)
    df5["rsi"] = rsi(df5["close"], RSI_PERIOD); df5["adx"] = adx(df5, ADX_PERIOD)
    df15 = df15.copy(); df15["ema9"] = ema(df15["close"], FAST_EMA); df15["ema21"] = ema(df15["close"], SLOW_EMA)
    c5 = df5.iloc[:-1]; c15 = df15.iloc[:-1]
    if len(c5) < 3 or len(c15) < 2: return "INITIALIZING", None, "इतिहास अपर्याप्त"
    last, prev, t15 = c5.iloc[-1], c5.iloc[-2], c15.iloc[-1]

    dff = dff.iloc[:-1].copy()
    if len(dff) < 20: return "INITIALIZING", None, "Futures इतिहास अपर्याप्त"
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
            if side == "CE" and DELTA_LOW
