FROM python:3.14-slim

WORKDIR /web
COPY esp-web-tools /web/esp-web-tools
COPY esptool-js /web/esptool-js
COPY usb-chip-inspect.js /web/
COPY serve.py index.html favicon.ico favicon-16x16.png favicon-32x32.png /web/
COPY --from=sp_packages sp-security-web/stamp.py /tmp/sp-security-stamp.py
COPY --from=sp_packages sp-security-web/src/security.js /tmp/security.js
RUN python /tmp/sp-security-stamp.py /tmp/security.js /web/sp-security.js \
    && rm /tmp/sp-security-stamp.py /tmp/security.js

COPY --from=dbmap_web map /web/map
COPY --from=dbmap_web display-time.js /web/
COPY --from=sp_packages sp-map-web/src/open-window.js /web/map/open-window.js
COPY --from=sp_packages sp-map-web/stamp.py /tmp/sp-map-stamp.py
COPY --from=sp_packages sp-map-web/src/map.js /tmp/map.js
COPY --from=sp_packages sp-map-web/vendor/leaflet /web/map/vendor/leaflet
RUN python /tmp/sp-map-stamp.py /tmp/map.js /web/sp-map.js /web/map/vendor/leaflet \
    && rm /tmp/sp-map-stamp.py /tmp/map.js

EXPOSE 8443
CMD ["python", "serve.py"]

COPY --from=sp_packages sp-firmware-web/src/firmware.js /web/sp-firmware.js
COPY --from=sp_packages sp-firmware-web/src/firmware.css /web/sp-firmware.css
COPY --from=sp_packages sp-status-web/src/status.js /web/sp-status.js
COPY --from=sp_packages sp-status-web/src/status.css /web/sp-status.css
COPY --from=sp_packages sp-hub-web/src/hub.js /web/sp-hub.js
COPY --from=sp_packages sp-hub-web/src/hub.css /web/sp-hub.css
COPY --from=sp_packages sp-device-pool-web/src/pool.js /web/sp-device-pool.js
COPY --from=sp_packages sp-device-pool-web/src/pool.css /web/sp-device-pool.css
