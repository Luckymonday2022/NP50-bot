import streamlit as st
from datetime import date, datetime
from nse import NSE
import pandas as pd
import math
from scipy.stats import norm

# ==================== 1. सर्किट ब्रेकर (सिर्फ OI बॉट के लिए) ====================
class TradeCircuitBreaker:
    SOFT_LIMIT = -1500.0
    HARD_LIMIT = -1800.0
    MAX_TRADES_PER_DAY = 1

    def __init__(self):
        self.current_date = date.today()
        self.daily_pnl = 0.0
        self.trade_count = 0
        self.hard_stopped = False
        self.soft_warned = False

    def reset_if_new_day(self):
        if date.today() != self.current_date:
            self.current_date = date.today()
            self.daily_pnl = 0.0
            self.trade_count = 0
            self.hard_stopped = False
            self.soft_warned = False

    def update_pnl(self, pnl: float):
        self.reset_if_new_day()
        self.daily_pnl = pnl
        if self.daily_pnl <= self.SOFT_LIMIT:
            self.soft_warned = True
        if self.daily_pnl <= self.HARD_LIMIT:
            self.hard_stopped = True

    def can_place_new_order(self) -> bool:
        self.reset_if_new_day()
        if self.hard_stopped or self.trade_count >= self.MAX_TRADES_PER_DAY:
            return False
        return True

    def record_trade(self):
        self.trade_count += 1

# ==================== 2. Greeks (Delta) ====================
def calculate_delta(S, K, T, r, sigma, option_type='call'):
    if T <= 0 or sigma <= 0:
        return 0.0
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    if option_type == 'call':
        return norm.cdf(d1)
    else:
        return norm.cdf(d1) - 1.0

# ==================== 3. OI स्ट्राइक तर्क ====================
def select_strike(chain, spot, expiry_date):
    calls = {int(k): v["ce"] for k, v in chain["chain"].items() if int(k) > spot and v["ce"]["oi"] > 0}
    puts  = {int(k): v["pe"] for k, v in chain["chain"].items() if int(k) < spot and v["pe"]["oi"] > 0}
    if not calls or not puts:
        return "डेटा अपर्याप्त है", None, None, None

    call_wall = max(calls, key=lambda k: calls[k]["oi"])
    put_wall  = max(puts,  key=lambda k: puts[k]["oi"])
    call_dist = call_wall - spot
    put_dist  = spot - put_wall

    today = date.today()
    days_to_expiry = (expiry_date - today).days
    T = max(days_to_expiry, 1) / 365.0
    r = 0.05

    if (call_dist <= put_dist * 1.5) and (put_dist <= call_dist * 1.5):
        return "साइडवेज बाजार | आज कोई स्पष्ट मौका नहीं है", None, None, None

    if call_dist > put_dist * 1.5:
        candidates = sorted([k for k in calls if k < call_wall])
        for k in candidates:
            opt = calls[k]
            iv = opt.get("iv", 0) / 100.0 if opt.get("iv") else 0.15
            delta = calculate_delta(spot, k, T, r, iv, 'call')
            ltp = opt.get("ltp", 0)
            if 0.45 <= delta <= 0.55 and ltp > 0:
                return f"तेजी | लक्ष्य Call स्ट्राइक: {k} (Delta: {delta:.2f})", opt, k, "CE"
        return "तेजी का संकेत, लेकिन सही Greeks वाला विकल्प नहीं मिला", None, None, None

    if put_dist > call_dist * 1.5:
        candidates = sorted([k for k in puts if k > put_wall])
        for k in candidates:
            opt = puts[k]
            iv = opt.get("iv", 0) / 100.0 if opt.get("iv") else 0.15
            delta = calculate_delta(spot, k, T, r, iv, 'put')
            ltp = opt.get("ltp", 0)
            if -0.55 <= delta <= -0.45 and ltp > 0:
                return f"मंदी | लक्ष्य Put स्ट्राइक: {k} (Delta: {delta:.2f})", opt, k, "PE"
        return "मंदी का संकेत, लेकिन सही Greeks वाला विकल्प नहीं मिला", None, None, None

# ==================== 4. सात रणनीतियां ====================
STRATEGY_ORDER = [
    "EMA Crossover",
    "VWAP Pullback",
    "Range Breakout",
    "Iron Condor",
    "Bull Put Spread",
    "Calendar Spread",
    "Moving Average",
]

STRATEGY_RULES = {
    "EMA Crossover": None,
    "VWAP Pullback": None,
    "Range Breakout": None,
    "Iron Condor": None,
    "Bull Put Spread": None,
    "Calendar Spread": None,
    "Moving Average": None,
}

def strategy_missing_requirements(name):
    if STRATEGY_RULES.get(name) is None:
        return "नियम/सेटिंग्स अपरिभाषित (Not Configured)"
    return None

# ==================== 5. पेज सेटअप ====================
st.set_page_config(page_title="Lucky's Trading Dashboard", page_icon="📈", layout="wide")

st.markdown("""
<style>
.dark-box {background-color:#0b1220; padding:14px; border-radius:12px; color:#e6edf3;}
.paper-badge {background-color:#1f6feb; color:white; padding:4px 10px; border-radius:6px; font-size:12px;}
</style>
""", unsafe_allow_html=True)

st.markdown("### 🍀 Lucky's | Trading Dashboard")

# ==================== 6. मोड स्विच ====================
if "active_view" not in st.session_state:
    st.session_state.active_view = "strategy"

col_main, col_oi = st.columns([3, 1])
with col_oi:
    if st.button("🔍 Open OI + Delta Paper Bot", use_container_width=True):
        st.session_state.active_view = "oi_bot"

# ==================== 7. मुख्य पैनल: सिर्फ STRATEGY CONTROL ====================
if st.session_state.active_view == "strategy":
    left, right = st.columns([2, 1])

    with left:
        st.markdown('<div class="dark-box">', unsafe_allow_html=True)
        c1, c2 = st.columns([2, 1])
        with c1:
            st.markdown("## NIFTY 50")
        with c2:
            st.markdown('<span class="paper-badge">PAPER MODE</span>', unsafe_allow_html=True)
        st.caption("कैंडलस्टिक चार्ट के लिए डेटा स्रोत अभी जोड़ा नहीं गया है।")
        st.markdown('</div>', unsafe_allow_html=True)

    with right:
        st.markdown("### STRATEGY CONTROL")
        if "master_on" not in st.session_state:
            st.session_state.master_on = False
        if "toggles" not in st.session_state:
            st.session_state.toggles = {name: False for name in STRATEGY_ORDER}
        if "runners" not in st.session_state:
            st.session_state.runners = {name: "Not Configured" for name in STRATEGY_ORDER}

        st.session_state.master_on = st.toggle("Master On / Off", value=st.session_state.master_on)

        selected = None
        for name in STRATEGY_ORDER:
            colA, colB = st.columns([3, 1])
            with colA:
                radio_choice = st.radio(
                    label=name, options=[name], key=f"radio_{name}", label_visibility="collapsed"
                )
            with colB:
                toggle_val = st.toggle(
                    label=f"toggle_{name}", value=st.session_state.toggles[name],
                    key=f"toggle_{name}", label_visibility="collapsed"
                )

            if toggle_val != st.session_state.toggles[name]:
                st.session_state.toggles[name] = toggle_val
                missing = strategy_missing_requirements(name)
                if toggle_val:
                    if missing:
                        st.session_state.runners[name] = "Not Configured"
                    else:
                        st.session_state.runners[name] = "Running" if st.session_state.master_on else "Ready"
                else:
                    if st.session_state.runners[name] == "Running":
                        st.session_state.runners[name] = "Stopped"

            st.caption(f"स्टेटस: **{st.session_state.runners[name]}** — {strategy_missing_requirements(name) or 'तैयार'}")
            if radio_choice == name:
                selected = name

        if not st.session_state.master_on:
            for name in STRATEGY_ORDER:
                if st.session_state.toggles[name] and st.session_state.runners[name] == "Running":
                    st.session_state.runners[name] = "Stopped"

        if st.button("Deploy Selected Strategy", use_container_width=True, type="primary"):
            if selected is None:
                st.warning("कोई रणनीति चुनें।")
            else:
                missing = strategy_missing_requirements(selected)
                if missing:
                    st.session_state.runners[selected] = "Not Configured"
                    st.error(f"{selected}: {missing}")
                else:
                    st.session_state.toggles[selected] = True
                    if st.session_state.master_on:
                        st.session_state.runners[selected] = "Running"
                        st.success(f"{selected} शुरू हो गई (पेपर मोड)।")
                    else:
                        st.session_state.runners[selected] = "Ready"
                        st.info(f"{selected} तैयार है, लेकिन Master Off है—नई एंट्री नहीं होगी।")
        st.caption("Example strategies")

# ==================== 8. OI + Delta पेपर बॉट (अलग मोड) ====================
elif st.session_state.active_view == "oi_bot":
    st.subheader("📈 OI + Delta + सर्किट ब्रेकर पेपर बॉट")
    if st.button("⬅ मुख्य पैनल पर वापस जाएं"):
        st.session_state.active_view = "strategy"

    if "paper_trades" not in st.session_state:
        st.session_state.paper_trades = []
    if "breaker" not in st.session_state:
        st.session_state.breaker = TradeCircuitBreaker()
    if "bot_active" not in st.session_state:
        st.session_state.bot_active = False

    col1, col2 = st.columns(2)
    with col1:
        if st.button("🟢 ON", use_container_width=True, disabled=st.session_state.bot_active):
            st.session_state.bot_active = True
    with col2:
        if st.button("🔴 OFF", use_container_width=True, disabled=not st.session_state.bot_active):
            st.session_state.bot_active = False

    if st.button("Paper Signal Detector", type="primary", use_container_width=True, disabled=not st.session_state.bot_active):
        with st.spinner("NSE से डेटा और Greeks कैलकुलेट कर रहे हैं..."):
            try:
                with NSE(download_folder=".") as nse:
                    expiry_str = nse.get_futures_expiry("nifty")[0]
                    expiry_date = datetime.strptime(expiry_str, "%d-%b-%Y").date()
                    chain = nse.compile_option_chain("nifty", expiry_date=expiry_date)
                    spot = chain["underlying"]
                    rec_text, option_data, strike, opt_type = select_strike(chain, spot, expiry_date)
                    breaker = st.session_state.breaker
                    breaker.reset_if_new_day()
                    if not breaker.can_place_new_order():
                        st.error("🛑 सर्किट ब्रेकर: आज का ट्रेड पूरा हो गया या हानि सीमा पार")
                    else:
                        st.metric("Nifty वर्तमान मूल्य", f"{spot:.2f}")
                        st.metric("समाप्ति तिथि", expiry_str)
                        st.metric("PCR", f"{chain['pcr']:.2f}")
                        if option_data:
                            entry_price = option_data["ltp"]
                            new_trade = {
                                "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                "Signal": rec_text.split('|')[0].strip(),
                                "Strike": strike,
                                "Type": opt_type,
                                "Entry Price": entry_price,
                                "Current Price": entry_price,
                                "PnL": 0.0,
                                "Status": "OPEN"
                            }
                            st.session_state.paper_trades.append(new_trade)
                            breaker.record_trade()
                            st.success(f"✅ पेपर ट्रेड लॉग: {rec_text} @ ₹{entry_price}")
                        else:
                            st.warning(f"इंतज़ार करें: {rec_text}")
            except Exception as e:
                st.error(f"डेटा प्राप्त करने में विफल: {e}")

    st.subheader("📝 आज के पेपर ट्रेड्स का रिकॉर्ड")
    if st.session_state.paper_trades:
        if st.button("🔄 लाइव PnL अपडेट करें", use_container_width=True):
            with st.spinner("लाइव प्राइस अपडेट..."):
                try:
                    with NSE(download_folder=".") as nse:
                        for trade in st.session_state.paper_trades:
                            if trade["Status"] == "OPEN":
                                expiry_str = nse.get_futures_expiry("nifty")[0]
                                expiry_date = datetime.strptime(expiry_str, "%d-%b-%Y").date()
                                chain = nse.compile_option_chain("nifty", expiry_date=expiry_date)
                                k = str(trade["Strike"])
                                o_type = "ce" if trade["Type"] == "CE" else "pe"
                                if k in chain["chain"]:
                                    new_ltp = chain["chain"][k][o_type]["ltp"]
                                    trade["Current Price"] = new_ltp
                                    trade["PnL"] = (new_ltp - trade["Entry Price"]) * 65
                        st.success("प्राइस अपडेट हो गई!")
                except Exception as e:
                    st.error(f"अपडेट विफल: {e}")
        df = pd.DataFrame(st.session_state.paper_trades)
        st.dataframe(df, use_container_width=True)
        total_pnl = df["PnL"].sum()
        st.session_state.breaker.update_pnl(total_pnl)
        if total_pnl < TradeCircuitBreaker.SOFT_LIMIT:
            st.warning("⚠️ दैनिक हानि चेतावनी सीमा पार")
        if total_pnl < TradeCircuitBreaker.HARD_LIMIT:
            st.error("🛑 कठोर विराम सीमा पार")
        elif total_pnl > 0:
            st.success(f"🎉 मुनाफा: ₹{total_pnl:.2f}")
        if st.button("आज के ट्रेड्स रीसेट करें"):
            st.session_state.paper_trades = []
            st.session_state.breaker = TradeCircuitBreaker()
            st.rerun()
    else:
        st.info("अभी तक कोई पेपर ट्रेड नहीं।")
