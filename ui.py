import base64
import os
from collections import defaultdict

import httpx
import streamlit as st

st.set_page_config(page_title="NeuroRoute", layout="centered")
st.title("NeuroRoute")
with st.form("request"):
    question = st.text_area("Question", placeholder="What is 12 * 850?")
    docs = st.checkbox("Search knowledge files", help="Use the recovery guide and other indexed notes as sources.")
    file = st.file_uploader("Image or audio (up to 3 MB)", type=["png", "jpg", "jpeg", "wav", "mp3"])
    mode = st.radio("Pipeline", ["adaptive", "fixed"], horizontal=True)
    submitted = st.form_submit_button("Run request")
if submitted and question.strip():
    payload = {"text": question, "documents": docs, "mode": mode}
    if file:
        if file.size > 3_000_000:
            st.error("Choose a file of 3 MB or less.")
            st.stop()
        suffix = file.name.rsplit(".", 1)[-1].lower()
        mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "wav": "audio/wav", "mp3": "audio/mpeg"}[suffix]
        payload["attachment"] = {"mime": mime, "data": base64.b64encode(file.getvalue()).decode()}
    try:
        with st.spinner("Running request…"):
            response = httpx.post(os.getenv("API_URL", "http://localhost:8000") + "/ask", json=payload, timeout=100)
            response.raise_for_status()
            r = response.json()
    except httpx.HTTPError as exc:
        st.error(f"Request failed: {exc}")
        st.stop()
    st.subheader("Guided answer" if r["sources"] else "Answer")
    if r["status"] == "answered":
        st.markdown(r["answer"])
    else:
        st.warning(r["answer"])
    st.caption(f'{r["status"]} · {r["confidence"]} confidence · {r["reason"]}')
    if r["sources"]:
        passages = defaultdict(list)
        for source in r["sources"]:
            passages[source["source"]].append(source["text"])
        st.markdown("**Retrieved sources**")
        for name, excerpts in passages.items():
            with st.expander(f"{name} · {len(excerpts)} excerpts"):
                for excerpt in excerpts:
                    st.text(excerpt)
    a, b, c = st.columns(3)
    a.metric("Latency", f'{r["latency_ms"]:.0f} ms')
    b.metric("Model calls", f'{r["model_calls"]} / {r["call_budget"]}')
    c.metric("Est. model cost", "Unknown" if r["cost_usd"] is None else f'${r["cost_usd"]:.6f}')
    with st.expander("Execution trace", expanded=r["status"] == "unavailable"):
        st.caption(f'Route: {r["route"]} · Run {r["id"]}')
        st.write(r["routing_reason"])
        st.dataframe(r["trace"], hide_index=True)
