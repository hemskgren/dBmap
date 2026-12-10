# SP Device Monitor

The monitor provides connectivity, availability windows, history, and recent
events. The event feed merges monitor transitions with diagnostic events
supplied by the host, including OTA and MQTT reconnect events.

Install the existing runtime bindings for the host's persistence and device
telemetry. Mount `DeviceMonitoringAPI(prefix=...).router(...)` under the
host's device collection prefix. Supply the host's read authorization
dependency and database session dependency. An optional `normalize_id`
callback resolves the host's identifier spelling to its canonical key.
By default identifiers are used as supplied.

The router exposes `GET /{node_id}/monitoring` and
`GET /{node_id}/monitoring/events` beneath that prefix. The event feed
defaults to 30 entries and accepts limits from 1 through 50. Hosts can embed
`DeviceMonitoringAPI.summary()` within their device detail response. Its
`events_endpoint` uses the same prefix and route definition as the router.

The host owns authorization policy, database sessions and device records,
and the diagnostic telemetry bindings. Acoustic observations, events,
tracks, and observation statistics are outside this package.
