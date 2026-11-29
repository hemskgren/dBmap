FROM python:3.14-slim

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY app /app/app
COPY --from=sp_packages sp-security /build/sp-security
RUN if ! ls /build/sp-security/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-security/wheels /build/sp-security; \
    fi \
    && pip install --no-cache-dir . /build/sp-security/wheels/*.whl \
    && rm -r /build/sp-security

ENV DBMAP_DATABASE_URL=sqlite:////data/bootstrap.db
EXPOSE 8443
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]
