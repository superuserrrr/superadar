FROM python:3.12-slim-bookworm AS translation
ARG ENABLE_TRANSLATION=1
WORKDIR /build
COPY requirements-translation.txt install_model.py ./
RUN if [ "$ENABLE_TRANSLATION" = 1 ]; then \
      pip install --no-cache-dir --target=/translator/python -r requirements-translation.txt && \
      python install_model.py /translator/model; \
    else mkdir -p /translator; fi

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RADAR_HOST=0.0.0.0 RADAR_INTERNAL_PORT=8787 RADAR_MODEL_DIR=/opt/translator/model
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    mkdir -m 700 /app/data && chown 10001:10001 /app/data
COPY --chown=10001:10001 . .
COPY --from=translation /translator /opt/translator
USER 10001:10001
EXPOSE 8787
CMD ["python", "app.py"]
