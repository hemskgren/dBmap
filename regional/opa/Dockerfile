FROM openpolicyagent/opa:1.21.1

COPY policies /policies
CMD ["run", "--server", "--addr=https://0.0.0.0:8181", "--tls-cert-file=/certs/opa.crt", "--tls-private-key-file=/certs/opa.key", "--watch", "/policies"]
