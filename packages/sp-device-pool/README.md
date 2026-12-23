# SP Device Pool

`src/sensor_platform/device_pool` defines the shared device ID pool contract and
numeric suffix rules. Hosts own persistence, authentication, authorization, and
the Local Hub or Regional Hub association. The current Regional implementation
records pool assignments for human planning; Local Hub allocation does not yet
enforce them.

Pools apply to the numeric suffix across device types. A range assigned to one
Local Hub can therefore cover IDs such as `EAR-001` and `OUT-001`. Hosts must
reject overlapping ranges assigned to different Local Hubs and retain the
initial suffix within its pool range.
