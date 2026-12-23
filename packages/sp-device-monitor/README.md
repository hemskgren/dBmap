# SP Device Monitor

The monitor provides connectivity, availability windows, history, and recent
events. It also exposes reusable cumulative-counter snapshot and fixed UTC
bucket helpers. Hosts retain ownership of their counter models, source-specific
field mappings, database sessions, and diagnostic telemetry bindings.
The Web counter renderer provides generic device-counter explanation text;
consumers supply product-specific sources and publish outcomes.

The event feed merges monitor transitions with diagnostic events supplied by
the host, including OTA and MQTT reconnect events.

Install the existing runtime bindings for the host's persistence and device
telemetry. Mount `DeviceMonitoringAPI(prefix=...).router(...)` under the
host's device collection prefix. Supply the host's read authorization
dependency and database session dependency. An optional `normalize_id`
callback resolves the host's identifier spelling to its canonical key.
By default identifiers are used as supplied.

The router exposes `GET /{node_id}/monitoring` and
`GET /{node_id}/monitoring/events` beneath that prefix. The merged event
collection returns `{node_id, pagination, items}` and follows the canonical
Hub list parameters: `page` (default 1), `page_size` (default 30, maximum 500),
`order` (`newest` or `oldest`), and `snapshot_id`. Its integer snapshot uses a
sequence shared by Hub-observed and device-reported events. The feed remains
bounded by the monitor and diagnostic retention limits. Hosts can embed
`DeviceMonitoringAPI.summary()` within their device detail response. Its
`events_endpoint` uses the same prefix and route definition as the router.

The host owns authorization policy, database sessions and device records,
and diagnostic telemetry bindings. The snapshot helper validates cumulative
uint32 counters against boot and sequence markers, calculates deltas, and
supports configured wrapping fields. The bucket helper updates host-owned
fixed UTC rings with saturating totals. Product-specific counters and acoustic
semantics remain outside this package.
