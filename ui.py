import base64
import os

import httpx
import streamlit as st

st.set_page_config(page_title="NeuroRoute", layout="centered")
st.title("NeuroRoute")
with st.form("request"):
    question = st.text_area("Question", placeholder="What is 12 * 850?")
    docs = st.checkbox("Use the recovery guide")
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
    st.subheader("Answer")
    st.write(r["answer"])
    st.caption(f'{r["status"]} · {r["confidence"]} confidence · {r["reason"]}')
    a, b, c = st.columns(3)
    a.metric("Latency", f'{r["latency_ms"]:.0f} ms')
    b.metric("Model calls", f'{r["model_calls"]} / {r["call_budget"]}')
    c.metric("Est. model cost", "Unknown" if r["cost_usd"] is None else f'${r["cost_usd"]:.6f}')
    st.subheader("Execution trace")
    st.caption(f'Route: {r["route"]} · Run {r["id"]}')
    st.write(r["routing_reason"])
    st.dataframe(r["trace"], hide_index=True)
    for source in r["sources"]:
        with st.expander(source["source"]):
            st.write(source["text"])
