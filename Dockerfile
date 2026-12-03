FROM python:3.12-slim
ARG PROFILE=api
WORKDIR /app
COPY requirements/ requirements/
RUN pip install --no-cache-dir -r requirements/${PROFILE}.txt
COPY nr/ nr/
COPY knowledge/ knowledge/
COPY ui.py .
RUN useradd --create-home worker \
    && mkdir -p /data /home/worker/.cache/huggingface \
    && chown -R worker:worker /data /home/worker/.cache
USER worker
