FROM python:3.14-slim

WORKDIR /app
COPY . /app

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
