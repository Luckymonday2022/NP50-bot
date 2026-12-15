import streamlit as st
from datetime import datetime, timedelta
from smartapi import SmartConnect
import pyotp
import pandas as pd
import requests

st.set_page_config(page_title="SmartAPI Data Test", page_icon="🔍", layout="centered")
st.title("🔍 Angel One SmartAPI — डेटा परीक्षण")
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
    return obj

if st.button("🔍 डेटा जाँच चलाएं", type="primary", use_container_width=True):
    with st.spinner("SmartAPI से डेटा ला रहे हैं..."):
        try:
            obj = get_session()
            st.success("✅ लॉगिन सफल")

            # 1) Nifty 5m कैंडल (Token 99926000)
            to_date = datetime.now()
            from_date = to_date - timedelta(days=3)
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
                st.dataframe(pd.DataFrame(
                    r5["data"][-5:],
                    columns=["time", "open", "high", "low", "close", "volume"]
                ))
            else:
                st.error(f"❌ 5m कैंडल नहीं मिले: {r5}")

            # 2) Nifty 15m कैंडल
            params15 = dict(params5, interval="FIFTEEN_MINUTE")
            r15 = obj.getCandleData(params15)
            if r15.get("status") and r15.get("data"):
                st.success(f"✅ Nifty 15m कैंडल मिले: {len(r15['data'])}")
            else:
                st.error(f"❌ 15m कैंडल नहीं मिले: {r15}")

            # 3) Scrip Master से Nifty Futures Token खोजें
            url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
            scrip = requests.get(url, timeout=30).json()
            nifty_fut = [
                s for s in scrip
                if s.get("name") == "NIFTY"
                and s.get("exch_seg") == "NFO"
                and s.get("instrumenttype") == "FUTIDX"
            ]
            if nifty_fut:
                nifty_fut.sort(key=lambda x: x.get("expiry", ""))
                fut = nifty_fut[0]
                st.success(f"✅ Nifty Futures Token मिला: {fut.get('token')} (expiry {fut.get('expiry')})")

                # 4) Futures 5m कैंडल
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
                st.error("❌ Scrip Master में Nifty Futures नहीं मिला")

            # 5) Greeks इंटरफ़ेस जाँच
            if hasattr(obj, "getOptionGreeks"):
                st.info("ℹ️ SDK में getOptionGreeks मौजूद है")
            else:
                st.warning("⚠️ SDK में getOptionGreeks नहीं है—इसे मैन्युअल रूप से जोड़ना होगा")

        except Exception as e:
            st.error(f"❌ परीक्षण विफल: {e}")
