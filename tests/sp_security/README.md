# SP Security verification

Build the SP Security wheel and browser module once and use an isolated context to supply those artifacts to the reference consumer and both Hub and Web image pairs. The `sp-security-clean-consumer` CI job shows the build and verification commands and compares the packaged browser modules byte for byte.

The Chrome integration test mounts that module into both Web shells and provides synthetic API responses. Set `SP_SECURITY_WEB_ARTIFACT` to the built `security.js` and run `pytest tests/sp_security/test_web_browser.py` with Chrome and loopback sockets available.

The [ingress runner](ingress/run.sh) starts disposable Local and Regional networks with the actual Nginx templates, a generated test certificate, synthetic credentials, and temporary databases. It requires the test Hub images tagged `sp-security-sprint1-check:hub-bootstrap` and `sp-security-sprint1-check:regional-hub`, plus the existing base test images named in the script. It exercises each Hub's real credential resolution and uses a deterministic test policy decision in place of OPA. The runner:

- Initializes each disposable DB with the prior image, starts the new image and verifies startup of the prior schema code afterward.
- Sends forged forwarding headers directly to the Hub and through Nginx. The credential must record only the ingress-observed address.
- Issues HTTPS session requests for 30 seconds per Hub, with eight concurrent workers and one tracked request credential per profile. Each request opens a fresh TLS connection. It reports the request count and latency distribution, Hub RSS and database and WAL sizes before and after the run, and reported queue drops.

The workload includes TLS and uses a test policy shim. It provides no telemetry-disabled baseline and does not measure production OPA latency, multi-process collector ownership or long-term stability. No ports are published. Do not aim the runner at existing deployment databases.

Compose trusts the Nginx service name in `SP_SECURITY_TRUSTED_PROXY_HOSTS` (default `nginx`) by resolving it per request. `SP_SECURITY_TRUSTED_PROXY_IPS` adds exact peers. With both empty, successful use can still be recorded and forwarded addresses are ignored. Neither setting accepts a subnet or a client address.

The Local sync CLI can report outbound success through a Unix datagram socket. For that optional path, make the same private runtime directory available to the CLI and Hub, configure `SP_SECURITY_OUTBOUND_SOCKET` in both processes, and install the SP wheel in the CLI environment. Both sides must use the same configured Regional credential and share permission to access the socket. The bridge reports success without forwarding a token or a source IP. Local reports this coverage as unavailable when the bridge is unconfigured.

## Collector ownership and recovery

The deployment's file-backed SQLite database identifies the collection domain. Workers sharing it must also share its parent directory, with working POSIX advisory locks and Unix datagram sockets. Each domain needs its own database and parent-directory permissions appropriate for credential metadata. The elected process keeps the lock through its final database flush. Standby processes relay through an authenticated local socket and can take over after an owner exits. No extra service is required. SQLite databases on filesystems without reliable advisory locking or Unix socket support are outside this verification.

Each worker and the owner have bounded queues. The writer retains one failed batch for up to 30 seconds between attempts. Usage and audit writes use separate idempotency markers, so an audit failure after a successful usage commit can be retried without duplicating usage. The API reports database unavailability, observed local drops and, after an unclean owner handoff, a continuity gap. The exact number of unpersisted events lost during process termination cannot be established. Worker drop counters apply to the serving worker.

Run `pytest tests/sp_security/test_domain.py tests/sp_security/test_usage.py tests/sp_security/test_foundation.py` against the installed wheel with local Unix sockets available. The foundation test uses two processes and disposable SQLite files. It checks configured identity, binding mismatch, rotation, rollback, and separate collector ownership. It does not start Compose or touch a deployment database. The domain test starts three independent processes, forwards events through the elected worker, terminates it, verifies replacement and retention ownership, and checks orderly shutdown and takeover. The tests use disposable SQLite files.

## Acceptance runs and rollback

The ingress runner seeds prior-image databases with synthetic Local devices, credentials and desired configuration and Regional users, credentials, and enrolled devices. It reopens each fixture with the prior image after exercising the upgraded Hub. Rollback retains additive Security tables and their rows. Prior images leave those tables unused. Back up or restore the complete database according to normal operating procedures if Security history must be preserved. Deployments that roll back stop recording Security events until an SP-enabled image is restored.

Set `SP_SECURITY_TEST_DURATION` to extend the workload. Run the same duration once normally and once with `SP_SECURITY_TEST_MODE=disabled` for a fixture-only baseline. The disabled harness bypasses the collector while keeping the API, TLS, database migrations and request path in place. The runner reports CPU time from the Hub PID's process counters, RSS, HTTPS latency, throughput, database size, journal mode and sidecar sizes at the two observations. These sidecar measurements do not capture transient peaks. Use `SP_SECURITY_TEST_MODE=faults` for a lock fault with eight concurrent request workers and deliberately small fixture-only queue and retry settings.

The [peer runner](ingress/peers.sh) uses two isolated Hub containers and real, TLS-protected OPA instances. It runs the actual Local sync CLI over HTTPS, checks the written device, calls the Regional peer client through its HTTP route, and verifies persisted outbound use in both Hubs. It also compares active OPA source fingerprints with the revisions described by the product adapters and checks a legacy credential followed by an observed rotation. The fingerprints attest to the matching loaded Rego package source. They do not describe mutable external policy data or claim equivalence to broader runtime state.

### Recorded local acceptance workload

The paired run exercised 90 seconds per mode and profile with eight concurrent HTTPS clients, one workload credential per profile, and one fresh TLS connection per session request. The table reports process counters and sample differences, including ordinary Hub work.

| Profile and mode | Requests | Requests/s | p50 / p95 ms | Hub CPU seconds | RSS change KiB | SQLite file bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local, disabled | 7,011 | 77.90 | 39.17 / 130.51 | 31.32 | +1,240 | 454,656 → 454,656 |
| Local, enabled | 8,500 | 94.44 | 31.54 / 60.70 | 33.26 | +1,944 | 454,656 → 454,656 |
| Regional, disabled | 6,343 | 70.48 | 47.18 / 170.47 | 57.69 | +7,456 | 311,296 → 311,296 |
| Regional, enabled | 6,618 | 73.53 | 51.65 / 121.02 | 65.00 | +8,028 | 311,296 → 311,296 |

Both profiles used SQLite DELETE journal mode. WAL and rollback-journal files were zero bytes or absent at the start and end observations. These measurements do not establish a transient journal high-water mark. The enabled runs reported zero drops. Enabled minus disabled Hub CPU time was +1.94 s for Local and +7.31 s for Regional, with different completed request counts. Enabled minus disabled RSS growth was +704 KiB and +572 KiB, respectively. CPU per completed request was 3.91 vs. 4.47 ms for Local and 9.82 vs. 9.09 ms for Regional. The throughput and latency samples varied with host load, so this single pair is not a controlled estimate of production telemetry overhead. The longer 30-minute target was not exercised.

The separate fault run sent traffic from eight distinct Docker source containers and retained five recent IPs for the shared credential in each Hub. With fixture-only queue, retention and retry settings, a held SQLite write lock triggered visible unavailability and bounded loss while HTTPS reads continued. After release, flushing recovered and the inactive credential's source records expired while the active credential continued to record use. The API reported 612 and 369 dropped writer events in the Local and Regional fault observations respectively.

When `SP_BROWSER_ASSET` points to the built module, the peer runner also exercises actual login and credential-detail rendering in Chrome, using both real Hub APIs and temporary loopback port mappings. Its loopback fixture serves the repository Web shells and relays API requests without replacing Hub responses.

The existing `hub_event_track.py --help` assertion for `{list,watch,summary}` failed on both the implementation branch and an archive of `main`. No Event & Track files were changed.

### Audit aggregate acceptance

`tests/sp_security/audit_acceptance.py` builds the current and previous Hub images and runs them with `--network none` against temporary databases. It does not select the running installation. The driver is `tests/sp_security/audit_drive.py`. It disables MQTT, Device Monitor, and the weather worker for the disposable process, substitutes a policy shim for OPA, and holds the collector interval so a burst can fill the production queue sizes before flushing. The numbers are in [Audit](../../docs/architecture/security-audit.md).

The run checks four things for both Local and Regional:

- The shared request mix on an empty database, compared with the previous image.
- A store seeded to the production denial cap, including suppression, credential rows, policy attempts, and the legacy row.
- Queue saturation, reported loss, and a later flush that still accepts usage and protected events.
- Startup of the previous image on the migrated database, its six-column audit write and usage update, then a forward start that marks those rows legacy.
