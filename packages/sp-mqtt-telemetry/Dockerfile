# Reusable Mosquitto image with the SP MQTT telemetry plugin.
# The build context is this directory. It does not copy dBmap source.
FROM eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4 AS plugin
USER root
COPY telemetry.c /src/telemetry.c
ARG MOSQUITTO_VERSION=2.1.4
ARG MOSQUITTO_SHA256=11de1aac1a700a85031e744ad6a93661835d8e716bc21d1e40c94eb507b670ef
RUN apk add --no-cache gcc musl-dev openssl-dev cjson-dev curl tar \
    && curl -fsSL -o /tmp/mosquitto.tar.gz \
        "https://github.com/eclipse-mosquitto/mosquitto/archive/refs/tags/v${MOSQUITTO_VERSION}.tar.gz" \
    && echo "${MOSQUITTO_SHA256}  /tmp/mosquitto.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/mosquitto.tar.gz -C /tmp \
    && gcc -fPIC -shared -O2 -I"/tmp/mosquitto-${MOSQUITTO_VERSION}/include" \
        -o /sp-mqtt-telemetry.so /src/telemetry.c -lcrypto

FROM eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4
COPY --from=plugin /sp-mqtt-telemetry.so /opt/sp-mqtt-telemetry.so
