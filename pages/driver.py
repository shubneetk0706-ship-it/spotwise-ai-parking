"""Driver page: the chat, the option cards, the map and live booking status."""
import folium
import streamlit as st
from streamlit_folium import st_folium

from spotwise import db, geo, graph

ss = st.session_state
if "chat" not in ss:
    ss.chat = graph.new_state()
    ss.log = [{"role": "assistant", "reply": graph.say(
        ss.chat, "Hey, Spotwise here. Tell me where you are headed and I will find you a verified spot. Hinglish chalega!", "",
        buttons=["SUV near Cyber Hub, 7 PM, 3 hours, under ₹150", "Udyog Vihar mein bike parking, 9 to 6", "How does Spotwise work?"])}]
    ss.seen = {}


def send(text: str):
    ss.chat = graph.chat(ss.chat, text)
    ss.log.append({"role": "user", "text": ss.chat["message"] or "(message not sent)"})  # the masked version, never the raw one
    ss.log.append({"role": "assistant", "reply": ss.chat["reply"]})
    b = ss.chat["reply"].get("booking")
    if b:
        ss.seen[b["id"]] = b["status"]


def card(c: dict, key: str, live: bool):
    with st.container(border=True):
        left, right = st.columns([3, 1.3])
        tags = [n for k, n in (("guard", "Guard"), ("cctv", "CCTV"), ("gated", "Gated"), ("covered", "Covered"), ("ev", "EV charging")) if c[k]]
        left.markdown(f"**{c['letter']}. {c['title']}**  \n{c['walk']} min walk (estimate), {c['free']} free, fits up to {c['fits']}")
        left.markdown("".join(f"<span class='sw-tag'>{t}</span>" for t in tags + (["Confirms at once"] if c["instant"] else ["Owner approves"])), unsafe_allow_html=True)
        right.markdown(f"<span class='sw-price'>₹{c['total']}</span><br><small>₹{c['rate']} per hour</small>", unsafe_allow_html=True)
        if live and right.button(f"Book {c['letter']}", key=key, type="primary", width="stretch"):
            send(f"Book {c['letter']}")
            st.rerun()


def show(item: dict, i: int, live: bool):
    if item["role"] == "user":
        with st.chat_message("user", avatar=":material/person:"):
            st.text(item["text"])  # plain text, so nothing a user types is rendered
        return
    r = item["reply"]
    with st.chat_message("assistant", avatar=":material/local_parking:"):
        st.write(r["text"])
        if r.get("source"):
            st.caption(f"Source: {r['source']}")
        for n, c in enumerate(r["cards"]):
            card(c, f"c{i}_{n}", live)
        b = r.get("booking")
        if b:
            st.markdown(f"<span class='sw-pill {b['status']}'>{b['status']}</span> &nbsp; {b['title']}, {b['start']:%a %d %b, %I:%M %p}, ₹{b['total']}", unsafe_allow_html=True)
        buttons = [x for x in r["buttons"] if not (r["cards"] and x.startswith("Book "))]
        if live and buttons:
            with st.container(horizontal=True):
                for n, label in enumerate(buttons):
                    if st.button(label, key=f"b{i}_{n}"):
                        send(label)
                        st.rerun()
        if i and not live:
            return
        if i:
            vote = st.feedback("thumbs", key=f"f{i}")
            if vote is not None and not item.get("voted"):
                item["voted"] = True
                db.log(ss.chat["user_id"], "feedback", "helpful" if vote else "not_helpful", ss.chat["intent"])


@st.fragment(run_every=4)
def watch():
    """Looks at the database every few seconds and speaks up when the owner answers."""
    for b in db.user_bookings(ss.chat["user_id"])[:3]:
        if ss.seen.get(b["id"], b["status"]) != b["status"] and b["status"] != "CANCELLED":
            ss.seen[b["id"]] = b["status"]
            ss.chat["reply"] = graph.booking_reply(ss.chat, b)
            ss.log.append({"role": "assistant", "reply": ss.chat["reply"]})
            st.rerun(scope="app")


def draw_map():
    place, cards = ss.chat["slots"].get("place"), ss.chat["results"]
    centre = (place["lat"], place["lon"]) if place else (28.4925, 77.0880)
    m = folium.Map(location=centre, zoom_start=15 if place else 14, control_scale=True)
    if place:
        folium.Marker(centre, tooltip=f"Going to {place['name']}", icon=folium.Icon(color="black", icon="flag")).add_to(m)
    points = [centre]
    for i, c in enumerate(cards):
        points.append((c["lat"], c["lon"]))
        folium.Marker(points[-1], tooltip=f"{graph.LETTERS[i]}. {c['title']}, ₹{c['total']}", icon=folium.DivIcon(
            icon_size=(34, 34), icon_anchor=(17, 17),
            html=f"<div style='background:#1F4FD8;color:#fff;border:2px solid #fff;border-radius:8px;width:34px;height:34px;"
                 f"font:700 17px/30px sans-serif;text-align:center;box-shadow:0 1px 4px #0006'>{graph.LETTERS[i]}</div>")).add_to(m)
    if cards:
        m.fit_bounds([[min(p[0] for p in points), min(p[1] for p in points)], [max(p[0] for p in points), max(p[1] for p in points)]], padding_top_left=(40, 40), padding_bottom_right=(40, 80), max_zoom=16)
    st_folium(m, height=380, width="stretch", returned_objects=[], key="map")


st.title("Where are you headed?")
talk, side = st.columns([1.7, 1], gap="large")
with side:
    draw_map()
    if ss.chat["slots"]:
        st.markdown(f"**Your request**  \n{graph.summary(ss.chat['slots'], 'en') or 'Tell me where, when and what you drive.'}")
    if place := ss.chat["slots"].get("place"):
        st.caption(f"{place['name']} on the map is approximate. The exact address comes after confirmation.")
    st.caption("Please do not type phone numbers, ID numbers or card details. If you do, I mask them. Type \"delete my data\" any time.")
with talk:
    start = max(0, len(ss.log) - 30)
    for i in range(start, len(ss.log)):
        show(ss.log[i], i, live=i == len(ss.log) - 1)
    watch()
text = st.chat_input("Try: Cyber Hub ke paas SUV parking, 7 baje, 3 ghante", max_chars=600)
if text:
    send(text)
    st.rerun()
