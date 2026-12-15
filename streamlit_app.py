import streamlit as st
from datetime import date, datetime, time, timedelta
from nse import NSE
from SmartApi import SmartConnect
import pyotp
import pandas as pd
import math, requests
import numpy as np
from scipy.stats import norm
import gspread
from google.oauth2.service_account import Credentials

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

# ==================== Google Sheets ====================
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

def get_gsheet_client():
    try:
        creds_dict = dict(st.secrets["gcp_service_account"])
        if "private_key" in creds_dict:
            creds_dict["private_key"] = creds_dict["private_key"].replace("\\n", "\n")
        creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
        return gspread.authorize(creds)
    except Exception as e:
        st.warning(f"Google Sheets कनेक्शन विफल: {e}")
        return None

def log_to_gsheet(row_dict):
    try:
        client = get_gsheet_client()
        if client is None:
            return False
        sheet_id = st.secrets["GOOGLE_SHEET_ID"]
        ws = client.open_by_key(sheet_id).sheet1
        if ws.cell(1, 1).value is None:
            ws.append_row(["Date", "Event", "Side", "Strike", "Entry", "Stop", "Target", "PnL", "Status"])
        ws.append_row([
            row_dict.get("Date", ""),
            row_dict.get("Event", ""),
            row_dict.get("Side", ""),
            row_dict.get("Strike", ""),
            row_dict.get("Entry", ""),
            row_dict.get("Stop", ""),
            row_dict.get("Target", ""),
            row_dict.get("PnL", ""),
            row_dict.get("Status", ""),
        ])
        return True
    except Exception as e:
        st.warning(f"Google Sheet में लॉग विफल: {e}")
        return False

# ==================== सर्किट ब्रेकर (OI बॉट) ====================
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
        log_to_gsheet({
            "Date": self.open_trade["Date"], "Event": "Trade Opened",
            "Side": side, "Strike": strike, "Entry": entry_price,
            "Stop": stop_price, "Target": target_price, "PnL": 0.0, "Status": "OPEN"
        })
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
        log_to_gsheet({
            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "Event": "Trade Closed", "Side": t["Side"], "Strike": t["Strike"],
            "Entry": t["Entry"], "Stop": t["Stop"], "Target": t["Target"],
            "PnL": t["PnL"], "Status": t["Status"]
        })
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

# ==================== SmartAPI सत्र ====================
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
    return df

def nearest_futures_token():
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
    r = requests.post(url, json={"name": "NIFTY", "expirydate": expiry_str}, headers=headers, timeout=30)
    return r.json()

def nearest_weekly_expiry():
    today = datetime.now()
    days_ahead = (1 - today.weekday()) % 7
    if days_ahead == 0: days_ahead = 7
    return (today + timedelta(days=days_ahead)).strftime("%d%b%Y").upper()

# ==================== EMA इंजन स्कैन ====================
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
    df15 = get_candles(obj, "NSE", "99926000", "FIFTEEN_MINUTE")
    fut = nearest_futures_token()
    if df5 is None or df15 is None or fut is None:
        return "ERROR", None, "5m/15m कैंडल या Futures अनुबंध उपलब्ध नहीं"
    dff = get_candles(obj, "NFO", fut["token"], "FIVE_MINUTE")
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
            if side == "CE" and DELTA_LOW <= d <= DELTA_HIGH:
                return g
            if side == "PE" and -DELTA_HIGH <= d <= -DELTA_LOW:
                return g
        return None

    if runner.open_trade:
        g_cur = find_delta_ok(runner.open_trade["Side"])
        if g_cur:
            est_premium = float(g_cur.get("ltp", 0) or 0)
            if est_premium > 0:
                runner.update_price(est_premium)
        if runner.open_trade and runner.open_trade["Status"] == "OPEN":
            return "TRADE ACTIVE", None, f"खुला: {runner.open_trade['Side']} {runner.open_trade['Strike']} @ {runner.open_trade['Entry']}"
        return "TRADE COMPLETED", None, "पोजीशन बंद"

    ok, msg = runner.can_open()
    if not ok: return "RISK LIMIT REACHED", None, msg

    if (bull_cross and t15["ema9"] > t15["ema21"] and last["close"] > max(last["ema9"], last["ema21"])
        and 55 <= last["rsi"] <= 70 and fut_price > vwap_last and vol_ok and last["adx"] > 25):
        g = find_delta_ok("CE")
        if g:
            entry = float(g.get("ltp", 0) or 0)
            if entry > 0:
                stop = entry * 0.70
                target = entry * 1.60
                ok2, msg2 = runner.open_trade_sim("CE", g.get("strikePrice", "N/A"), expiry_str, entry, stop, target)
                return ("SIGNAL DETECTED" if ok2 else "RISK LIMIT REACHED"), {"side":"CE","spot":last["close"],"delta":g.get("delta"),"expiry":expiry_str,"entry":entry,"stop":stop,"target":target}, msg2
        return "SCANNING", None, "तेजी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    if (bear_cross and t15["ema9"] < t15["ema21"] and last["close"] < min(last["ema9"], last["ema21"])
        and 30 <= last["rsi"] <= 45 and fut_price < vwap_last and vol_ok and last["adx"] > 25):
        g = find_delta_ok("PE")
        if g:
            entry = float(g.get("ltp", 0) or 0)
            if entry > 0:
                stop = entry * 0.70
                target = entry * 1.60
                ok2, msg2 = runner.open_trade_sim("PE", g.get("strikePrice", "N/A"), expiry_str, entry, stop, target)
                return ("SIGNAL DETECTED" if ok2 else "RISK LIMIT REACHED"), {"side":"PE","spot":last["close"],"delta":g.get("delta"),"expiry":expiry_str,"entry":entry,"stop":stop,"target":target}, msg2
        return "SCANNING", None, "मंदी सिग्नल, पर Delta फ़िल्टर में विकल्प नहीं"

    return "SCANNING", None, "कोई मान्य सिग्नल नहीं"

# ==================== रजिस्ट्री ====================
STRATEGY_ORDER = ["EMA Crossover","VWAP Pullback","Range Breakout","Iron Condor","Bull Put Spread","Calendar Spread","Moving Average"]
STRATEGY_RULES = {name: None for name in STRATEGY_ORDER}
STRATEGY_RULES["EMA Crossover"] = {"configured": True}
def strategy_missing_requirements(name):
    return None if STRATEGY_RULES.get(name) else "नियम/सेटिंग्स अपरिभाषित (Not Configured)"

# ==================== UI ====================
st.set_page_config(page_title="Lucky's Trading Dashboard", page_icon="📈", layout="wide")
st.markdown("""
<style>
.dark-box {background-color:#0b1220; padding:14px; border-radius:12px; color:#e6edf3;}
.paper-badge {background-color:#1f6feb; color:white; padding:4px 10px; border-radius:6px; font-size:12px;}
</style>
""", unsafe_allow_html=True)
st.markdown("### 🍀 Lucky's | Trading Dashboard")

if "active_view" not in st.session_state: st.session_state.active_view = "strategy"
if "ema_runner" not in st.session_state: st.session_state.ema_runner = EmaPaperRunner()
col_main, col_oi = st.columns([3,1])
with col_oi:
    if st.button("🔍 Open OI + Delta Paper Bot", use_container_width=True):
        st.session_state.active_view = "oi_bot"

if st.session_state.active_view == "strategy":
    left, right = st.columns([2,1])
    with left:
        st.markdown('<div class="dark-box">', unsafe_allow_html=True)
        c1, c2 = st.columns([2,1])
        with c1: st.markdown("## NIFTY 50")
        with c2: st.markdown('<span class="paper-badge">PAPER MODE</span>', unsafe_allow_html=True)
        st.caption("कैंडलस्टिक चार्ट के लिए डेटा स्रोत अभी जोड़ा नहीं गया है।")
        st.markdown('</div>', unsafe_allow_html=True)
    with right:
        st.markdown("### STRATEGY CONTROL")
        if "master_on" not in st.session_state: st.session_state.master_on = False
        if "toggles" not in st.session_state: st.session_state.toggles = {n: False for n in STRATEGY_ORDER}
        if "runners" not in st.session_state: st.session_state.runners = {n: "Not Configured" for n in STRATEGY_ORDER}
        st.session_state.master_on = st.toggle("Master On / Off", value=st.session_state.master_on)
        selected = None
        for name in STRATEGY_ORDER:
            colA, colB = st.columns([3,1])
            with colA:
                rc = st.radio(label=name, options=[name], key=f"radio_{name}", label_visibility="collapsed")
            with colB:
                tv = st.toggle(label=f"toggle_{name}", value=st.session_state.toggles[name], key=f"toggle_{name}", label_visibility="collapsed")
            if tv != st.session_state.toggles[name]:
                st.session_state.toggles[name] = tv
                miss = strategy_missing_requirements(name)
                if tv:
                    st.session_state.runners[name] = "Not Configured" if miss else ("Running" if st.session_state.master_on else "Ready")
                    if not miss and st.session_state.master_on:
                        log_to_gsheet({
                            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                            "Event": "Strategy Deployed", "Side": "", "Strike": "",
                            "Entry": "", "Stop": "", "Target": "", "PnL": "", "Status": "Running"
                        })
                else:
                    if st.session_state.runners[name] == "Running": st.session_state.runners[name] = "Stopped"
            st.caption(f"स्टेटस: **{st.session_state.runners[name]}** — {strategy_missing_requirements(name) or 'तैयार'}")
            if rc == name: selected = name
        if not st.session_state.master_on:
            for name in STRATEGY_ORDER:
                if st.session_state.toggles[name] and st.session_state.runners[name] == "Running":
                    st.session_state.runners[name] = "Stopped"

        if st.button("Deploy Selected Strategy", use_container_width=True, type="primary"):
            if selected is None: st.warning("कोई रणनीति चुनें।")
            else:
                miss = strategy_missing_requirements(selected)
                if miss:
                    st.session_state.runners[selected] = "Not Configured"; st.error(f"{selected}: {miss}")
                else:
                    st.session_state.toggles[selected] = True
                    if st.session_state.master_on:
                        st.session_state.runners[selected] = "Running"; st.success(f"{selected} शुरू हो गई (पेपर मोड)।")
                    else:
                        st.session_state.runners[selected] = "Ready"; st.info(f"{selected} तैयार है, लेकिन Master Off है—नई एंट्री नहीं होगी।")
        st.caption("Example strategies")

        if st.session_state.toggles["EMA Crossover"] and st.session_state.master_on:
            if st.button("📡 EMA स्कैन करें", use_container_width=True):
                with st.spinner("SmartAPI से डेटा और संकेतक जाँच रहे हैं..."):
                    try:
                        runner = st.session_state.ema_runner
                        status, sig, reason = ema_engine_scan(runner)
                        st.info(f"स्टेटस: **{status}** — {reason}")
                        if sig:
                            st.success(f"सिग्नल: {sig['side']} | Spot {sig['spot']:.2f} | Delta {sig['delta']} | Expiry {sig['expiry']} | Entry {sig['entry']} | Stop {sig['stop']:.2f} | Target {sig['target']:.2f}")
                    except Exception as e:
                        st.error(f"स्कैन विफल: {e}")

            runner = st.session_state.ema_runner
            st.markdown("#### 📝 EMA पेपर ट्रेड रिकॉर्ड")
            all_trades = runner.trades + ([runner.open_trade] if runner.open_trade else [])
            if all_trades:
                st.dataframe(pd.DataFrame(all_trades), use_container_width=True)
                st.info(f"दैनिक PnL: ₹{runner.daily_pnl:.2f} | आज के ट्रेड: {runner.trades_today}/{MAX_TRADES_PER_DAY} | लगातार हानि: {runner.consecutive_losses}")
            else:
                st.info("अभी कोई EMA पेपर ट्रेड नहीं।")

            st.markdown("#### 📊 Google Sheet से पूरा इतिहास")
            try:
                client = get_gsheet_client()
                if client:
                    sheet_id = st.secrets["GOOGLE_SHEET_ID"]
                    ws = client.open_by_key(sheet_id).sheet1
                    data = ws.get_all_records()
                    if data:
                        st.dataframe(pd.DataFrame(data), use_container_width=True)
                    else:
                        st.info("Google Sheet अभी खाली है।")
            except Exception as e:
                st.warning(f"Google Sheet पढ़ने में विफल: {e}")

elif st.session_state.active_view == "oi_bot":
    st.subheader("📈 OI + Delta + सर्किट ब्रेकर पेपर बॉट")
    if st.button("⬅ मुख्य पैनल पर वापस जाएं"): st.session_state.active_view = "strategy"
    if "paper_trades" not in st.session_state: st.session_state.paper_trades = []
    if "breaker" not in st.session_state: st.session_state.breaker = TradeCircuitBreaker()
    if "bot_active" not in st.session_state: st.session_state.bot_active = False
    c1, c2 = st.columns(2)
    with c1:
        if st.button("🟢 ON", use_container_width=True, disabled=st.session_state.bot_active): st.session_state.bot_active = True
    with c2:
        if st.button("🔴 OFF", use_container_width=True, disabled=not st.session_state.bot_active): st.session_state.bot_active = False
    if st.button("Paper Signal Detector", type="primary", use_container_width=True, disabled=not st.session_state.bot_active):
        with st.spinner("NSE से डेटा..."):
            try:
                with NSE(download_folder=".") as nse:
                    expiry_str = nse.get_futures_expiry("nifty")[0]
                    expiry_date = datetime.strptime(expiry_str, "%d-%b-%Y").date()
                    chain = nse.compile_option_chain("nifty", expiry_date=expiry_date)
                    spot = chain["underlying"]
                    st.metric("Nifty वर्तमान मूल्य", f"{spot:.2f}")
                    st.metric("समाप्ति तिथि", expiry_str)
                    st.metric("PCR", f"{chain['pcr']:.2f}")
            except Exception as e: st.error(f"डेटा प्राप्त करने में विफल: {e}")
