# Sensor Platform connectivity recovery verification

The shared MQTT recovery path is exercised by the firmware fast gate.
The callback replay covers delayed and immediate failure, duplicate
callbacks, synchronous errors, stale watchdog wakes, and Stage 3
GOT_IP through verified progress. The test uses a fake monotonic clock
and SDK primitives. Run it with the firmware fast gate:

```sh
./firmware/scripts/run_firmware_fast_gate.sh --host-only
```

ESP-IDF 6.1.1 is the primary EAR development track. Use the supported
5.4.4 EAR target when qualifying compatibility and rollback. Match the
diagnostic profile on both builds, and record app identity, SDK, hardware
revision, boot identity and generated configuration. The PCM verification
profile exposes capture, Audio Engine and Observation UART diagnostics.

## Controlled target verification

1. Select an isolated test device and verify its stable USB identity,
   current boot, effective MQTT/HTTPS endpoints, MAC and route. Establish
   a fresh Hub and UART baseline with an unaffected peer. Use timestamped
   UART and API capture. Verify Desired matches the running firmware.
2. On an approved lab gateway, match only the device and MQTT service.
   For a host with Docker DNAT, match the ingress interface and device
   address plus the original destination and port. Use a short in-kernel
   timeout, independent cleanup and cleanup on interruption. Validate the
   rule in check mode before applying it, record match counters and
   confirm removal. Abort if device identity, evidence or isolation is
   uncertain.
3. Test DROP and active TCP rejection separately through at least one
   failed reconnect. Correlate transport entry, terminal failure and
   retry arm. After restoration, require same-boot MQTT progress and
   fresh Hub health. Use UART and the Observation API to correlate
   publication and receipt by Observation ID and report sequence.
4. Test Wi-Fi loss/GOT_IP and Stage 3 separately. Verified MQTT progress
   completes Stage 3. CONNACK alone is insufficient. Keep the one-hour
   reboot policy and an HTTPS-only interruption as separate trials.
5. Compare capture attempt, PCM publication, Audio Engine consumption and
   Hub delivery independently. Track RAM, largest blocks, since-boot
   minima and stack margins. Sampled resource data cannot resolve every
   TLS allocation peak or establish CPU utilization or DMA headroom.

Firmware-map defaults, endpoint compatibility and rollback requirements
remain applicable. Verify TLS identity against the actual DNS name or
IP SAN. For unicast-only builds, audit existing NVS and provisioning
responses for unsupported `.local` or empty MQTT hosts.

[Recovery verification and outstanding cases](https://github.com/hemskgren/dBmap/issues/124) ·
[Resource evidence](https://github.com/hemskgren/dBmap/issues/100) ·
[HTTPS Desired](https://github.com/hemskgren/dBmap/issues/106)
