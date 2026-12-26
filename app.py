"""Spotwise app. Run with: streamlit run app.py"""
import streamlit as st

from spotwise import config, db, llm

st.set_page_config(page_title="Spotwise", page_icon="🅿️", layout="wide")


@st.cache_resource
def _database():
    return db.connect()


_database()
st.markdown("""<style>
.block-container{padding-top:3.2rem;max-width:1180px}
.sw-tag{display:inline-block;background:#F1F4F9;border-radius:6px;padding:1px 8px;margin:0 4px 4px 0;font-size:.82rem}
.sw-price{font-size:1.45rem;font-weight:700;font-variant-numeric:tabular-nums}
.sw-pill{display:inline-block;border-radius:6px;padding:2px 10px;font-weight:600;font-size:.85rem}
.PENDING{background:#FFE9B8;color:#5B3B00}.CONFIRMED{background:#CDEFD8;color:#0B4A23}
.DECLINED,.EXPIRED,.CANCELLED{background:#E6E9F0;color:#3B455C}
[data-testid="stColumn"]:has(iframe){position:sticky;top:4rem;align-self:flex-start}
</style>""", unsafe_allow_html=True)

page = st.navigation([st.Page("pages/driver.py", title="Find parking", icon=":material/local_parking:", default=True),
                      st.Page("pages/owner.py", title="Owner", icon=":material/garage_home:"),
                      st.Page("pages/control_room.py", title="Control room", icon=":material/shield:")])
with st.sidebar:
    st.caption("Student prototype by Team Trifecta. Spaces are sample data and no payment is taken.")
    st.caption(f"AI model: {config.LLM_MODEL if llm.enabled() else 'off, running on rules'}")
page.run()
