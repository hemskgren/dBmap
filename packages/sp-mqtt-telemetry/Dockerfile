FROM eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4
USER root
COPY telemetry.c /src/telemetry.c
RUN apk add --no-cache gcc musl-dev openssl-dev cjson-dev curl tar \
    && curl -fsSL https://github.com/eclipse-mosquitto/mosquitto/archive/refs/tags/v2.1.4.tar.gz \
        | tar -xz -C /tmp \
    && gcc -fPIC -shared -O2 -I/tmp/mosquitto-2.1.4/include \
        -o /sp-mqtt-telemetry.so /src/telemetry.c -lcrypto \
    && rm -rf /tmp/mosquitto-2.1.4
USER 1883
