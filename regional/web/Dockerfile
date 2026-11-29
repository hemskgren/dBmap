FROM python:3.14-slim

WORKDIR /web
COPY esp-web-tools /web/esp-web-tools
COPY esptool-js /web/esptool-js
COPY usb-chip-inspect.js /web/
COPY serve.py index.html /web/
EXPOSE 8443
CMD ["python", "serve.py"]
