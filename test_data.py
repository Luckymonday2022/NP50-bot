import streamlit as st
from datetime import datetime, timedelta
from SmartApi import SmartConnect
import pyotp
import pandas as pd
import requests

st.set_page_config(page_title="SmartAPI Data Test", page_icon="🔍", layout="centered")
st.title("🔍 Angel One SmartAPI — डेटा परीक्षण v2")
st.caption("यह केवल डेटा जाँच है। कोई ऑर्डर नहीं, कोई पैसा नहीं।")

def get_session():
    api_key = st.secrets["ANGEL_API_KEY"].strip()
    client_code = st.secrets["ANGEL_CLIENT_CODE"].strip()
    pin = st.secrets["ANGEL_PIN"].strip()
    totp_secret = st.secrets["ANGEL_TOTP_SECRET"].strip()

    obj = SmartConnect(api_key=api_key)
    totp = pyotp.TOTP(totp_secret).now()
    data = obj.generateSession(client_code, pin, totp)
    if not data.get("status"):
        raise Exception(f"लॉगिन विफल: {data}")
    return obj, data["data"]["jwtToken"]

def get_option_greeks(auth_token, api_key, underlying="NIFTY", expiry="30DEC2025"):
    """
    Angel One optionGreek endpoint सीधे कॉल करें।
    यह फ़ंक्शन SDK में नहीं है, इसलिए requests से कॉल कर रहे हैं।
    """
    url = "https://apiconnect.angelone.in/rest/secure/angelbroking/marketData/v1/optionGreek"
    headers = {
        "Authorization": f"Bearer {auth_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
    }
    payload = {"name": underlying, "expirydate": expiry}
    r = requests.post(url, json=payload, headers=headers, timeout=30)
    return r.json()

def nearest_futures(scrip):
    """आज से निकटतम भविष्य की समाप्ति वाला Nifty Futures चुनें"""
    today = datetime.now()
    candidates = []
    for s in scrip:
        if s.get("name") == "NIFTY" and s.get("exch_seg") == "NFO" and s.get("instrumenttype") == "FUTIDX":
            try:
                exp = datetime.strptime(s.get("expiry", ""), "%d%b%Y")
                if exp >= today:
                    candidates.append((exp, s))
            except Exception:
                continue
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]

if st.button("🔍 डेटा जाँच चलाएं", type="primary", use_container_width=True):
    with st.spinner("SmartAPI से डेटा ला रहे हैं..."):
        try:
            obj, auth_token = get_session()
            st.success("✅ लॉगिन सफल")

            to_date = datetime.now()
            from_date = to_date - timedelta(days=3)

            # 1) Nifty 5m
            params5 = {
                "exchange": "NSE",
                "symboltoken": "99926000",
                "interval": "FIVE_MINUTE",
                "fromdate": from_date.strftime("%Y-%m-%d %H:%M"),
                "todate": to_date.strftime("%Y-%m-%d %H:%M"),
            }
            r5 = obj.getCandleData(params5)
            if r5.get("status") and r5.get("data"):
                st.success(f"✅ Nifty 5m कैंडल मिले: {len(r5['data'])}")
                st.dataframe(pd.DataFrame(r5["data"][-5:], columns=["time","open","high","low","close","volume"]))
            else:
                st.error(f"❌ 5m कैंडल नहीं मिले: {r5}")

            # 2) Nifty 15m
            r15 = obj.getCandleData(dict(params5, interval="FIFTEEN_MINUTE"))
            if r15.get("status") and r15.get("data"):
                st.success(f"✅ Nifty 15m कैंडल मिले: {len(r15['data'])}")
            else:
                st.error(f"❌ 15m कैंडल नहीं मिले: {r15}")

            # 3) निकटतम Futures अनुबंध
            url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
            scrip = requests.get(url, timeout=30).json()
            fut = nearest_futures(scrip)
            if fut:
                st.success(f"✅ निकटतम Nifty Futures: Token {fut.get('token')} (expiry {fut.get('expiry')})")
                params_fut = {
                    "exchange": "NFO",
                    "symboltoken": fut["token"],
                    "interval": "FIVE_MINUTE",
                    "fromdate": from_date.strftime("%Y-%m-%d %H:%M"),
                    "todate": to_date.strftime("%Y-%m-%d %H:%M"),
                }
                rf = obj.getCandleData(params_fut)
                if rf.get("status") and rf.get("data"):
                    st.success(f"✅ Futures 5m कैंडल मिले: {len(rf['data'])}")
                else:
                    st.error(f"❌ Futures कैंडल नहीं मिले: {rf}")
            else:
                st.error("❌ Scrip Master में कोई भविष्य Nifty Futures नहीं मिला")

            # 4) विकल्प Greeks जाँच
            # निकटतम साप्ताहिक समाप्ति (उदाहरण के लिए अगला मंगलवार)
            today = datetime.now()
            days_ahead = (1 - today.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            nearest_tue = today + timedelta(days=days_ahead)
            expiry_str = nearest_tue.strftime("%d%b%Y").upper()

            greeks = get_option_greeks(auth_token, st.secrets["ANGEL_API_KEY"].strip(), "NIFTY", expiry_str)
            if greeks.get("status") and greeks.get("data"):
                st.success(f"✅ Greeks डेटा मिला (expiry {expiry_str})")
                st.dataframe(pd.DataFrame(greeks["data"][:5]))
            else:
                st.warning(f"⚠️ Greeks नहीं मिला ({expiry_str}): {greeks}")

        except Exception as e:
            st.error(f"❌ परीक्षण विफल: {e}")
