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

    def can_place_new_order(self) -> bool:
        self.reset_if_new_day()
        if self.hard_stopped or self.trade_count >= self.MAX_TRADES_PER_DAY:
            return False
        return True

    def record_trade(self):
        self.trade_count += 1

# ---------- 2. स्ट्राइक चयन तर्क (मौका खोजने वाला) ----------
def select_strike(chain, spot):
    calls = {int(k): v["ce"] for k, v in chain["chain"].items()
             if int(k) > spot and v["ce"]["oi"] > 0}
    puts  = {int(k): v["pe"] for k, v in chain["chain"].items()
             if int(k) < spot and v["pe"]["oi"] > 0}
             
    if not calls or not puts:
        return "डेटा अपर्याप्त है", None

    call_wall = max(calls, key=lambda k: calls[k]["oi"])
    put_wall  = max(puts,  key=lambda k: puts[k]["oi"])
    call_dist = call_wall - spot
    put_dist  = spot - put_wall

    # अगर दोनों तरफ का दबाव लगभग बराबर है, तो कोई ट्रेड नहीं
    if (call_dist <= put_dist * 1.5) and (put_dist <= call_dist * 1.5):
        return "साइडवेज बाजार | आज कोई स्पष्ट मौका नहीं है", None
        
    # तेजी का मौका
    if call_dist > put_dist * 1.5:
        candidates = [k for k in calls if k < call_wall]
        target = max(candidates) if candidates else None
        if target:
            return f"तेजी | लक्ष्य Call स्ट्राइक: {target}", calls[target]
        return "तेजी का संकेत, लेकिन सही स्ट्राइक नहीं मिला", None
        
    # मंदी का मौका
    if put_dist > call_dist * 1.5:
        candidates = [k for k in puts if k > put_wall]
        target = min(candidates) if candidates else None
        if target:
            return f"मंदी | लक्ष्य Put स्ट्राइक: {target}", puts[target]
        return "मंदी का संकेत, लेकिन सही स्ट्राइक नहीं मिला", None

# ---------- 3. Streamlit पेज सेटअप ----------
st.set_page_config(page_title="Nifty Paper Bot", page_icon="📈", layout="centered")
st.title("📈 Nifty 50 साप्ताहिक विकल्प पेपर ट्रेडिंग")
st.caption("केवल पेपर ट्रेडिंग, कोई वास्तविक ऑर्डर नहीं")

if "paper_trades" not in st.session_state:
    st.session_state.paper_trades = []
if "breaker" not in st.session_state:
    st.session_state.breaker = TradeCircuitBreaker()

# सिग्नल जांचने का बटन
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
                    
                    # मौका मिला है या नहीं, इसके आधार पर मैसेज
                    if option_data:
                        st.success(f"**मौका मिला! सिफारिश**: {rec_text}")
                        entry_price = option_data["ltp"]
                        
                        # नया ट्रेड रिकॉर्ड करें
                        new_trade = {
                            "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                            "Signal": rec_text.split('|')[0].strip(),
                            "Strike": option_data.get("strike", "N/A"),
                            "Entry Price": entry_price,
                            "Current Price": entry_price,
                            "PnL": 0.0,
                            "Status": "OPEN"
                        }
                        st.session_state.paper_trades.append(new_trade)
                        breaker.record_trade()
                        st.info(f"✅ पेपर ट्रेड लॉग किया गया: {rec_text} @ ₹{entry_price}")
                    else:
                        # अगर साइडवेज है या स्ट्राइक नहीं मिला
                        st.warning(f"**इंतज़ार करें**: {rec_text}")
                        st.info("आज कोई पेपर ट्रेड नहीं लिया गया।")

        except Exception as e:
            st.error(f"डेटा प्राप्त करने में विफल: {e}")

# ---------- 4. पेपर ट्रेड्स की लिस्ट दिखाएं ----------
st.divider()
st.subheader("📝 आज के पेपर ट्रेड्स का रिकॉर्ड")

if st.session_state.paper_trades:
    df = pd.DataFrame(st.session_state.paper_trades)
    st.dataframe(df, use_container_width=True)
    
    total_pnl = df["PnL"].sum()
    if total_pnl < TradeCircuitBreaker.SOFT_LIMIT:
        st.warning(f"⚠️ दैनिक हानि ₹{abs(total_pnl):.0f} हो चुकी है (चेतावनी सीमा ₹{abs(TradeCircuitBreaker.SOFT_LIMIT):.0f})")
    if total_pnl < TradeCircuitBreaker.HARD_LIMIT:
        st.error(f"🛑 कठोर विराम! दैनिक हानि ₹{abs(total_pnl):.0f} हो चुकी है (सीमा ₹{abs(TradeCircuitBreaker.HARD_LIMIT):.0f})")

    if st.button("आज के ट्रेड्स रीसेट करें"):
        st.session_state.paper_trades = []
        st.session_state.breaker = TradeCircuitBreaker()
        st.rerun()
else:
    st.info("अभी तक कोई पेपर ट्रेड नहीं किया गया है। ऊपर बटन दबाएं।")
