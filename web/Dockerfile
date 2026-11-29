FROM python:3.14-slim

WORKDIR /app
COPY . /app

COPY --from=sp_packages sp-security-web/src/security.js /app/sp-security.js

EXPOSE 443
CMD ["python", "serve.py"]
