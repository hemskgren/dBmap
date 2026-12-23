FROM python:3.14-slim

WORKDIR /app
COPY . /app
COPY --from=sp_packages sp-observation-web/src/lifecycle.js /tmp/sp-observation-lifecycle.js
COPY --from=sp_packages sp-observation-web/src/tab.js /tmp/sp-observation-tab.js
COPY --from=sp_packages sp-observation-web/src/admission.js /app/sp-observation-admission.js
COPY --from=sp_packages sp-event-web/src/events.js /app/sp-event.js
COPY --from=sp_packages sp-device-web/src/device.js /app/sp-device.js
COPY --from=sp_packages sp-device-web/src/device.css /app/sp-device.css
COPY --from=sp_packages sp-hub-web/src/hub.js /app/sp-hub.js
COPY --from=sp_packages sp-hub-web/src/hub.css /app/sp-hub.css
COPY --from=sp_packages sp-device-monitor/web/counter-stats.js /app/sp-device-counter-stats.js
RUN cat /tmp/sp-observation-lifecycle.js /tmp/sp-observation-tab.js /app/observation-lifecycle.js > /tmp/observation-lifecycle.js \
    && mv /tmp/observation-lifecycle.js /app/observation-lifecycle.js \
    && rm /tmp/sp-observation-lifecycle.js /tmp/sp-observation-tab.js

COPY --from=sp_packages sp-security-web/stamp.py /tmp/sp-security-stamp.py
COPY --from=sp_packages sp-security-web/src/security.js /tmp/security.js
RUN python /tmp/sp-security-stamp.py /tmp/security.js /app/sp-security.js \
    && rm /tmp/sp-security-stamp.py /tmp/security.js

COPY --from=sp_packages sp-map-web/src/open-window.js /app/map/open-window.js
COPY --from=sp_packages sp-map-web/stamp.py /tmp/sp-map-stamp.py
COPY --from=sp_packages sp-map-web/src/map.js /tmp/map.js
COPY --from=sp_packages sp-map-web/vendor/leaflet /app/map/vendor/leaflet
RUN python /tmp/sp-map-stamp.py /tmp/map.js /app/sp-map.js /app/map/vendor/leaflet \
    && rm /tmp/sp-map-stamp.py /tmp/map.js

EXPOSE 443
CMD ["python", "serve.py"]

COPY --from=sp_packages sp-firmware-web/src/firmware.js /app/sp-firmware.js
COPY --from=sp_packages sp-firmware-web/src/firmware.css /app/sp-firmware.css
COPY --from=sp_packages sp-status-web/src/status.js /app/sp-status.js
COPY --from=sp_packages sp-status-web/src/status.css /app/sp-status.css
COPY --from=sp_packages sp-firmware-web/src/builder.js /app/sp-firmware-builder.js
