FROM python:3.14-slim

ARG SP_APPLICATION_REVISION=
ENV SP_APPLICATION_REVISION=${SP_APPLICATION_REVISION}

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY app /app/app
COPY --from=sp_packages sp-security /build/sp-security
COPY --from=sp_packages sp-observation /build/sp-observation
COPY --from=sp_packages sp-event /build/sp-event
RUN if ! ls /build/sp-observation/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-observation/wheels /build/sp-observation; \
    fi \
    && if ! ls /build/sp-event/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-event/wheels /build/sp-event; \
    fi \
    && if ! ls /build/sp-security/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-security/wheels /build/sp-security; \
    fi \
    && pip install --no-cache-dir . \
      /build/sp-security/wheels/*.whl \
      /build/sp-observation/wheels/*.whl \
      /build/sp-event/wheels/*.whl \
    && rm -r /build/sp-security /build/sp-observation /build/sp-event

ENV DBMAP_DATABASE_URL=sqlite:////data/observations.db
EXPOSE 8443
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]
