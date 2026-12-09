FROM python:3.14-slim

WORKDIR /app
COPY . /app

COPY --from=sp_packages sp-security-web/stamp.py /tmp/sp-security-stamp.py
COPY --from=sp_packages sp-security-web/src/security.js /tmp/security.js
RUN python /tmp/sp-security-stamp.py /tmp/security.js /app/sp-security.js \
    && rm /tmp/sp-security-stamp.py /tmp/security.js

EXPOSE 443
CMD ["python", "serve.py"]
