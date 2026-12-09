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

EXPOSE 8443
CMD ["python", "serve.py"]
