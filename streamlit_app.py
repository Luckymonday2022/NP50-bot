import streamlit as st
from datetime import date, datetime
from nse import NSE

class TradeCircuitBreaker:
    SOFT_LIMIT = -1500.0
    HARD_LIMIT = -1800.0
    MAX_TRADES_PER_DAY = 1
    def __init__(self):
        self.current_date = date.today()
        self.daily_pnl = 0.0
        self.trade_count = 0
        self.hard_stopped = False
    def reset_if_new_day(self):
        if date.today() != self.current_date:
            self.current_date = date.today()
            self.daily_pnl = 0.0
            self.trade_count = 0
            self.hard_stopped = False
    def can_place_new_order(self) -> bool:
        self.reset_if_new_day()
        return not self.hard_stopped and self.trade_count < self.MAX_TRADES_PER_DAY
    def record_trade(self):
        self.trade_count += 1

def select_strike(chain, spot):
    calls = {int(k): v["ce"] for k, v in chain["chain"].items()
             if int(k) > spot and v["ce"]["oi"] > 0}
    puts  = {int(k): v["pe"] for k, v in chain["chain"].items()
             if int(k) < spot and v["pe"]["oi"] > 0}
    if not calls or not puts:
        return "अपर्याप्त डेटा"

    call_wall = max(calls, key=lambda k: calls[k]["oi"])
    put_wall  = max(puts,  key=lambda k: puts[k]["oi"])
    call_dist = call_wall - spot
    put_dist  = spot - put_wall

    if call_dist > put_dist * 1.5:
        # तेजी: Call OI दीवार के नीचे ATM के करीब
        candidates = [k for k in calls if k < call_wall]
        target = max(candidates) if candidates else None
        return f"तेजी | लक्ष्य Call स्ट्राइक: {target if target else 'कोई उपयुक्त नहीं'}"
    elif put_dist > call_dist * 1.5:
        candidates = [k for k in puts if k > put_wall]
        target = min(candidates) if candidates else None
        return f"मंदी | लक्ष्य Put स्ट्राइक: {target if target else 'कोई उपयुक्त नहीं'}"
    else:
        return "साइडवेज | Bull Put Spread का सुझाव"

def fetch_data_and_recommend():
    try:
        with NSE(download_folder=".") as nse:
            # निकटतम समाप्ति तिथि
            expiry_str = nse.get_futures_expiry("nifty")[0]
            expiry_date = datetime.strptime(expiry_str, "%d-%b-%Y").date()
            # संकलित विकल्प श्रृंखला (OI, LTP, IV, Max Pain, PCR सहित)
            chain = nse.compile_option_chain("nifty", expiry_date=expiry_date)
            spot = chain["underlying"]
            rec = select_strike(chain, spot)
            breaker = TradeCircuitBreaker()
            if not breaker.can_place_new_order():
                return None, "सर्किट ब्रेकर: आज का ट्रेड पूरा हो गया या हानि सीमा पार"
            breaker.record_trade()
            return {
                "spot": spot,
                "expiry": expiry_str,
                "recommendation": rec,
                "max_call_oi": chain["max_coi"],
                "max_put_oi": chain["max_poi"],
                "pcr": chain["pcr"],
                "trade_count": breaker.trade_count,
            }, None
    except Exception as e:
        return None, f"डेटा प्राप्त करने में विफल: {e}"

st.set_page_config(page_title="Nifty Paper Bot", page_icon="📈", layout="centered")
st.title("📈 Nifty 50 साप्ताहिक विकल्प पेपर ट्रेडिंग")
st.caption("केवल पेपर ट्रेडिंग, कोई वास्तविक ऑर्डर नहीं")

if st.button("सिग्नल जांचें", type="primary", use_container_width=True):
    with st.spinner("NSE से डेटा प्राप्त कर रहे हैं..."):
        result, error = fetch_data_and_recommend()
    if error:
        st.error(error)
    else:
        st.metric("Nifty वर्तमान मूल्य", f"{result['spot']:.2f}")
        st.metric("समाप्ति तिथि", result["expiry"])
        st.metric("Max Call OI (प्रतिरोध)", result["max_call_oi"])
        st.metric("Max Put OI (समर्थन)", result["max_put_oi"])
        st.metric("PCR", f"{result['pcr']:.2f}")
        st.success(f"**सिफारिश**: {result['recommendation']}")
        st.info(f"आज का ट्रेड क्रमांक: {result['trade_count']}/1")
