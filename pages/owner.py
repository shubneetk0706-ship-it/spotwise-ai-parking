"""Owner page: sign in, answer requests, list a space."""
import streamlit as st

from spotwise import config, db, geo, guardrails

ss = st.session_state
st.title("Your spaces")

if "owner" not in ss:
    a, b = st.columns(2, gap="large")
    with a.form("login"):
        st.subheader("Sign in")
        name, pin = st.text_input("Name"), st.text_input("PIN", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            owner, error = db.owner_login(name, pin)
            if owner:
                ss.owner = owner
                st.rerun()
            st.error(error)
    with b.form("register"):
        st.subheader("New owner")
        name, pin = st.text_input("Name", key="rn"), st.text_input("Choose a PIN (4 to 8 digits)", type="password", key="rp")
        if st.form_submit_button("Create account"):
            owner, error = db.owner_register(name, pin)
            if owner:
                ss.owner = owner
                st.rerun()
            st.error(error)
    if config.DEMO_MODE:
        st.info("Demo owners: Asha 1111, Vikram 2222, Neeraj 3333. Set DEMO_MODE=0 to hide this.")
    st.stop()

top, out = st.columns([5, 1])
top.write(f"Signed in as {ss.owner['name']}")
if out.button("Sign out"):
    del ss["owner"]
    st.rerun()


@st.fragment(run_every=4)
def inbox():
    rows = db.owner_bookings(ss.owner["id"])
    waiting = [r for r in rows if r["status"] == "PENDING"]
    st.subheader(f"Waiting for you: {len(waiting)}")
    if not waiting:
        st.write("No open requests. New ones appear here by themselves.")
    for r in waiting:
        with st.container(border=True):
            left = max(1, round((r["expires"] - config.now()).total_seconds() / 60))
            st.markdown(f"**{r['title']}**  \n{r['vehicle']}, {r['start']:%a %d %b %I:%M %p} to {r['end']:%a %d %b %I:%M %p}, ₹{r['total']}  \nAnswer within {left} min")
            yes, no, _ = st.columns([1, 1, 3])
            for col, label, accept in ((yes, "Accept", True), (no, "Decline", False)):
                if col.button(label, key=f"{label}{r['id']}", type="primary" if accept else "secondary", width="stretch"):
                    status = db.owner_decide(r["id"], ss.owner["id"], accept)
                    st.toast({"CONFIRMED": "Accepted. The driver has the gate code.", "DECLINED": "Declined. The driver will see other spots.",
                              None: "This request has expired or was cancelled."}[status])
                    st.rerun(scope="fragment")
    done = [r for r in rows if r["status"] != "PENDING"][:8]
    if done:
        st.subheader("Recent")
        st.dataframe([{"Space": r["title"], "Vehicle": r["vehicle"], "From": f"{r['start']:%d %b %I:%M %p}", "To": f"{r['end']:%d %b %I:%M %p}",
                       "₹": r["total"], "Status": r["status"], "Gate code": r["gate_code"] or ""} for r in done], hide_index=True)


inbox_tab, spaces_tab, add_tab = st.tabs(["Requests", "My spaces", "List a space"])
with inbox_tab:
    inbox()
with spaces_tab:
    mine = db.owner_listings(ss.owner["id"])
    if not mine:
        st.write("No spaces yet. Add one under \"List a space\".")
    for l in mine:
        with st.container(border=True):
            a, b = st.columns([4, 1])
            a.markdown(f"**{l['title']}**  \n{l['area']}, {l['capacity']} space{'s' if l['capacity'] > 1 else ''}, up to {l['fits']}, ₹{l['rate']} per hour  \n"
                       + {"LIVE": "Live", "PAUSED": "Paused, drivers cannot see it", "REVIEW": "Waiting for our check", "REJECTED": "Not approved"}[l["status"]])
            if l["status"] in ("LIVE", "PAUSED"):
                new = "PAUSED" if l["status"] == "LIVE" else "LIVE"
                if b.button("Pause" if new == "PAUSED" else "Resume", key=f"p{l['id']}"):
                    db.set_listing_status(l["id"], new, owner_id=ss.owner["id"])
                    st.rerun()
with add_tab, st.form("add"):
    title = st.text_input("Short name", placeholder="Covered bay, Udyog Vihar Phase 4", max_chars=80)
    area = st.selectbox("Area", list(geo.PLACES))
    address = st.text_input("Exact address", help="Private. A driver sees it only after you accept.", max_chars=200)
    note = st.text_input("How to get in", placeholder="Gate 2, show the code to the guard", max_chars=200)
    x, y = st.columns(2)
    lat = x.number_input("Latitude", value=None, format="%.5f", help="Right-click the spot on openstreetmap.org and choose Show address. Leave empty to use the centre of the area.")
    lon = y.number_input("Longitude", value=None, format="%.5f")
    x, y, z = st.columns(3)
    fits = x.selectbox("Biggest vehicle", ["SUV", "Car", "Bike"])
    capacity = y.number_input("How many spaces", 1, 200, 1)
    rate = z.number_input("₹ per hour", 5, 500, 30)
    x, y, z = st.columns(3)
    day_rate = x.number_input("₹ for a day", 20, 3000, 200)
    hours = y.slider("Open hours", 0, 24, (8, 22))
    weekends = z.checkbox("Open on weekends", True)
    features = st.multiselect("What is there", ["cctv", "guard", "covered", "gated", "ev"], format_func=lambda k: {"cctv": "CCTV", "guard": "Guard", "covered": "Covered", "gated": "Gated", "ev": "EV charging"}[k])
    instant = st.checkbox("Confirm bookings at once, without asking me")
    allowed = st.checkbox("I own this space or have permission from the owner or society to offer it")
    if st.form_submit_button("Send for checking", type="primary"):
        pin = geo.known_place(area)
        la, lo = lat if lat is not None else pin["lat"], lon if lon is not None else pin["lon"]
        check = guardrails.check_input(f"{title} {note}")
        if len(title.strip()) < 5 or len(address.strip()) < 8:
            st.error("Add a short name and the exact address.")
        elif not allowed:
            st.error("Please confirm that you may offer this space.")
        elif not geo.in_box(la, lo):
            st.error("That pin is outside Gurugram.")
        elif hours[1] <= hours[0]:
            st.error("Closing time must be after opening time.")
        elif day_rate < rate:
            st.error("The day rate cannot be lower than one hour.")
        elif check["block"] or check["pii"]:
            st.error("Please keep names, phone numbers and rules about people out of the listing.")
        else:
            db.add_listing(ss.owner["id"], title=guardrails.clean(title), area=area, address=address.strip(), entry_note=guardrails.clean(note), lat=la, lon=lo, rate=rate,
                           day_rate=day_rate, capacity=capacity, fits=fits, open_hour=hours[0], close_hour=hours[1], weekends=weekends, instant=instant,
                           **{k: k in features for k in ("cctv", "guard", "covered", "gated", "ev")})
            st.success("Sent. It goes live after a person on our team checks it.")
