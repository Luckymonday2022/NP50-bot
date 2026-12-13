import streamlit as st
import asyncio
from datetime import date, datetime
from brokerkit import create_broker, Exchange, Segment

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
    calls = [s for s in chain if s.strike > spot and s.call_oi > 0]
    puts  = [s for s in chain if s.strike < spot and s.put_oi > 0]

    if not calls or not puts:
        return "अपर्याप्त डेटा"

    call_wall = max(calls, key=lambda s: s.call_oi)
    put_wall  = max(puts,  key=lambda s: s.put_oi)

    call_dist = call_wall.strike - spot
    put_dist  = spot - put_wall.strike

    if call_dist > put_dist * 1.5:
        candidates = [s for s in calls if 0.4 <= (s.call_delta or 0) <= 0.6 and s.strike < call_wall.strike]
        target = max(candidates, key=lambda s: s.strike) if candidates else None
        return f"तेजी | लक्ष्य Call स्ट्राइक: {target.strike if target else 'कोई उपयुक्त नहीं'}"
    elif put_dist > call_dist * 1.5:
        candidates = [s for s in puts if 0.4 <= abs(s.put_delta or 0) <= 0.6 and s.strike > put_wall.strike]
        target = min(candidates, key=lambda s: s.strike) if candidates else None
        return f"मंदी | लक्ष्य Put स्ट्राइक: {target.strike if target else 'कोई उपयुक्त नहीं'}"
    else:
        return "साइडवेज | Bull Put Spread का सुझाव"

# ---------- 3. सभी अनुबंधों से स्वयं समाप्ति तिथि निकालें ----------
async def get_nearest_expiry(broker):
    # सभी अनुबंध प्राप्त करें
    instruments = await broker.instruments.fetch_instruments()
    
    # NIFTY के सभी विकल्प अनुबंधों को फ़िल्टर करें
    nifty_options = [
        i for i in instruments 
        if i.symbol and "NIFTY" in i.symbol.upper() and i.segment == Segment.FNO
    ]
    
    if not nifty_options:
        raise Exception("कोई NIFTY विकल्प अनुबंध नहीं मिला")
    
    # सभी समाप्ति तिथियां निकालें और डुप्लिकेट हटाएं
    expiries = set()
    for opt in nifty_options:
        if opt.expiry:
            expiries.add(opt.expiry)
    
    # क्रमबद्ध करें और निकटतम भविष्य की तिथि लौटाएं
    today = date.today()
    future_expiries = sorted([e for e in expiries if e >= today])
    
    if not future_expiries:
        raise Exception("कोई भविष्य की समाप्ति तिथि नहीं मिली")
    
    return future_expiries[0]

# ---------- 4. डेटा प्राप्त करना और सिफारिश ----------
async def fetch_data_and_recommend():
    try:
        api_key = st.secrets["ANGEL_API_KEY"].strip()
        client_code = st.secrets["ANGEL_CLIENT_CODE"].strip()
        pin = st.secrets["ANGEL_PIN"].strip()
        totp_secret = st.secrets["ANGEL_TOTP_SECRET"].strip()
    except Exception as e:
        return None, f"क्रेडेंशियल पढ़ने में विफल: {e}"

    try:
        broker = await create_broker(
            "angelone",
            api_key=api_key,
            client_code=client_code,
            mpin=pin,
            totp_secret=totp_secret,
        )
    except Exception as e:
        return None, f"लॉगिन विफल: {e}"

    try:
        # स्वयं निकटतम समाप्ति तिथि निकालें
        nearest_expiry = await get_nearest_expiry(broker)
        
        # विकल्प श्रृंखला प्राप्त करें
        chain = await broker.analytics.get_option_chain(
            underlying="NIFTY", expiry=nearest_expiry
        )
        quote = await broker.market.get_quote("NIFTY", exchange=Exchange.NSE, segment=Segment.INDEX)
        spot = float(quote.last_price)

        breaker = TradeCircuitBreaker()
        
        if not breaker.can_place_new_order():
            return None, "सर्किट ब्रेकर: आज का ट्रेड पूरा हो गया या हानि सीमा पार"

        rec = select_strike(chain, spot)
        breaker.record_trade()

        return {
            "spot": spot,
            "expiry": nearest_expiry,
            "recommendation": rec,
            "trade_count": breaker.trade_count,
            "daily_pnl": breaker.daily_pnl,
        }, None
    except Exception as e:
        return None, f"डेटा प्राप्त करने में विफल: {e}"
    finally:
        await broker.close()

# ---------- 5. Streamlit पेज ----------
st.set_page_config(page_title="Nifty Paper Bot", page_icon="📈", layout="centered")
st.title("📈 Nifty 50 साप्ताहिक विकल्प पेपर ट्रेडिंग")
st.caption("केवल पेपर ट्रेडिंग, कोई वास्तविक ऑर्डर नहीं")

if st.button("सिग्नल जांचें", type="primary", use_container_width=True):
    with st.spinner("डेटा प्राप्त कर रहे हैं..."):
        result, error = asyncio.run(fetch_data_and_recommend())

    if error:
        st.error(error)
    else:
        st.metric("Nifty वर्तमान मूल्य", f"{result['spot']:.2f}")
        st.metric("समाप्ति तिथि", result["expiry"])
        st.success(f"**सिफारिश**: {result['recommendation']}")
        st.info(f"आज का ट्रेड क्रमांक: {result['trade_count']}/1 | दैनिक P&L: ₹{result['daily_pnl']:.2f}")

st.divider()
st.caption("⚠️ चेतावनी: यह केवल पेपर ट्रेडिंग टूल है, निवेश सलाह नहीं है। विकल्प व्यापार में जोखिम है।")
