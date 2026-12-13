import streamlit as st
from datetime import date, datetime
from nse import NSE
import pandas as pd

# ---------- 1. दैनिक सर्किट ब्रेकर ----------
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

# ---------- 2. स्ट्राइक चयन तर्क ----------
def select_strike(chain, spot):
    calls = {int(k): v["ce"] for k, v in chain["chain"].items()
             if int(k) > spot and v["ce"]["oi"] > 0}
    puts  = {int(k): v["pe"] for k, v in chain["chain"].items()
             if int(k) < spot and v["pe"]["oi"] > 0}
    if not calls or not puts:
        return "अपर्याप्त डेटा", None

    call_wall = max(calls, key=lambda k: calls[k]["oi"])
    put_wall  = max(puts,  key=lambda k: puts[k]["oi"])
    call_dist = call_wall - spot
    put_dist  = spot - put_wall

    if call_dist > put_dist * 1.5:
        candidates = [k for k in calls if k < call_wall]
        target = max(candidates) if candidates else None
        if target:
            return f"तेजी | लक्ष्य Call स्ट्राइक: {target}", calls[target]
        return "तेजी | कोई उपयुक्त नहीं", None
    elif put_dist > call_dist * 1.5:
        candidates = [k for k in puts if k > put_wall]
        target = min(candidates) if candidates else None
        if target:
            return f"मंदी | लक्ष्य Put स्ट्राइक: {target}", puts[target]
        return "मंदी | कोई उपयुक्त नहीं", None
    else:
        return "साइडवेज | Bull Put Spread का सुझाव", None

# ---------- 3. Streamlit पेज सेटअप ----------
st.set_page_config(page_title="Nifty Paper Bot", page_icon="📈", layout="centered")
st.title("📈 Nifty 50 साप्ताहिक विकल्प पेपर ट्रेडिंग")
st.caption("केवल पेपर ट्रेडिंग, कोई वास्तविक ऑर्डर नहीं")

# सिस्टम स्टेट (डेटा याद रखने के लिए)
if "paper_trades" not in st.session_state:
    st.session_state.paper_trades = []  # खाली लिस्ट
if "breaker" not in st.session_state:
    st.session_state.breaker = TradeCircuitBreaker()

# सिग्नल जांचने का बटन (नाम बदल दिया गया है)
if st.button("Paper Signal Detector", type="primary", use_container_width=True):
    with st.spinner("NSE से डेटा प्राप्त कर रहे हैं..."):
        try:
            with NSE(download_folder=".") as nse:
                expiry_str = nse.get_futures_expiry("nifty")[0]
                expiry_date = datetime.strptime(expiry_str, "%d-%b-%Y").date()
                chain = nse.compile_option_chain("nifty", expiry_date=expiry_date)
                
                spot = chain["underlying"]
                rec_text, option_data = select_strike(chain, spot)
                
                breaker = st.session_state.breaker
                breaker.reset_if_new_day()
                
                if not breaker.can_place_new_order():
                    st.error("🛑 सर्किट ब्रेकर: आज का ट्रेड पूरा हो गया या हानि सीमा पार")
                else:
                    st.metric("Nifty वर्तमान मूल्य", f"{spot:.2f}")
                    st.metric("समाप्ति तिथि", expiry_str)
                    st.metric("PCR", f"{chain['pcr']:.2f}")
                    st.success(f"**सिफारिश**: {rec_text}")
                    
                    # अगर कोई विकल्प मिला है, तो उसे पेपर ट्रेड के तौर पर सेव करें
                    if option_data:
                        entry_price = option_data["ltp"]
                        new_trade = {
                            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                            "Signal": rec_text.split('|')[0].strip(),
                            "Strike": option_data.get("strike", "N/A"),
                            "Entry Price": entry_price,
                            "Current Price": entry_price,  # अभी के लिए सेम
                            "PnL": 0.0,
                            "Status": "OPEN"
                        }
                        st.session_state.paper_trades.append(new_trade)
                        breaker.record_trade()
                        st.info(f"✅ पेपर ट्रेड लॉग किया गया: {rec_text} @ ₹{entry_price}")
                    else:
                        st.warning("कोई सटीक स्ट्राइक नहीं मिला, इसलिए ट्रेड लॉग नहीं किया गया।")

        except Exception as e:
            st.error(f"डेटा प्राप्त करने में विफल: {e}")

# ---------- 4. पेपर ट्रेड्स की लिस्ट दिखाएं ----------
st.divider()
st.subheader("📝 आज के पेपर ट्रेड्स का रिकॉर्ड")

if st.session_state.paper_trades:
    df = pd.DataFrame(st.session_state.paper_trades)
    st.dataframe(df, use_container_width=True)
    
    # कुल PnL की गणना
    total_pnl = df["PnL"].sum()
    if total_pnl < TradeCircuitBreaker.SOFT_LIMIT:
        st.warning(f"⚠️ दैनिक हानि ₹{abs(total_pnl):.0f} हो चुकी है (चेतावनी सीमा ₹{abs(TradeCircuitBreaker.SOFT_LIMIT):.0f})")
    if total_pnl < TradeCircuitBreaker.HARD_LIMIT:
        st.error(f"🛑 कठोर विराम! दैनिक हानि ₹{abs(total_pnl):.0f} हो चुकी है (सीमा ₹{abs(TradeCircuitBreaker.HARD_LIMIT):.0f})")

    # रीसेट बटन (अगले दिन के लिए)
    if st.button("आज के ट्रेड्स रीसेट करें"):
        st.session_state.paper_trades = []
        st.session_state.breaker = TradeCircuitBreaker()
        st.rerun()
else:
    st.info("अभी तक कोई पेपर ट्रेड नहीं किया गया है। ऊपर बटन दबाएं।")
