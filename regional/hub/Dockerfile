FROM python:3.14-slim

ARG SP_APPLICATION_REVISION=
ENV SP_APPLICATION_REVISION=${SP_APPLICATION_REVISION}

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY app /app/app
COPY --from=sp_packages sp-firmware /build/sp-firmware
COPY --from=firmware_map targets.json /app/firmware-map.json
ENV DBMAP_FIRMWARE_MAP=/app/firmware-map.json
COPY --from=sp_packages sp-security /build/sp-security
COPY --from=sp_packages sp-device-management /build/sp-device-management
COPY --from=sp_packages sp-device-pool /build/sp-device-pool
RUN if ! ls /build/sp-firmware/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-firmware/wheels /build/sp-firmware; \
    fi \
    && if ! ls /build/sp-security/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-security/wheels /build/sp-security; \
    fi \
    && if ! ls /build/sp-device-management/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-device-management/wheels /build/sp-device-management; \
    fi \
    && if ! ls /build/sp-device-pool/wheels/*.whl >/dev/null 2>&1; then \
      pip wheel --no-deps --wheel-dir /build/sp-device-pool/wheels /build/sp-device-pool; \
    fi \
    && pip install --no-cache-dir . /build/sp-firmware/wheels/*.whl /build/sp-security/wheels/*.whl /build/sp-device-management/wheels/*.whl /build/sp-device-pool/wheels/*.whl \
    && rm -r /build/sp-firmware /build/sp-security /build/sp-device-management /build/sp-device-pool

EXPOSE 8443
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]
