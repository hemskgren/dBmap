# SP Security verification

Build the SP Security wheel and browser module once and use an isolated context to supply those artifacts to the reference consumer and both Hub and Web image pairs. The `sp-security-clean-consumer` CI job shows the build and verification commands and compares the packaged browser modules byte for byte.

The Chrome integration test mounts that module into both Web shells and provides synthetic API responses. Set `SP_SECURITY_WEB_ARTIFACT` to the built `security.js` and run `pytest tests/sp_security/test_web_browser.py` with Chrome and loopback sockets available.

The [ingress runner](ingress/run.sh) starts disposable Local and Regional networks with the actual Nginx templates, a generated test certificate, synthetic credentials, and temporary databases. It requires the test Hub images tagged `sp-security-sprint1-check:hub-bootstrap` and `sp-security-sprint1-check:regional-hub`, plus the existing base test images named in the script. It exercises each Hub's real credential resolution and uses a deterministic test policy decision in place of OPA. The runner:

- Initializes each disposable DB with the prior image, starts the new image and verifies startup of the prior schema code afterward.
- Sends forged forwarding headers directly to the Hub and through Nginx. The credential must record only the ingress-observed address.
- Issues HTTPS session requests for 30 seconds per Hub, with eight concurrent workers and one tracked request credential per profile. Each request opens a fresh TLS connection. It reports the request count and latency distribution, Hub RSS and database and WAL sizes before and after the run, and reported queue drops.

The workload includes TLS and uses a test policy shim. It provides no telemetry-disabled baseline and does not measure production OPA latency, multi-process collector ownership or long-term stability. No ports are published. Do not aim the runner at existing deployment databases.

Deployments must set their own exact Nginx socket-peer addresses in `SP_SECURITY_TRUSTED_PROXY_IPS` for IP attribution. With the setting empty, successful use can still be recorded and forwarded addresses are ignored. An address in this setting must identify only trusted ingress and must be updated if that ingress address changes.

The Local sync CLI can report outbound success through a Unix datagram socket. For that optional path, make the same private runtime directory available to the CLI and Hub, configure `SP_SECURITY_OUTBOUND_SOCKET` in both processes, and install the SP wheel in the CLI environment. Both sides must use the same configured Regional credential and share permission to access the socket. The bridge reports success without forwarding a token or a source IP. Local reports this coverage as unavailable when the bridge is unconfigured.
