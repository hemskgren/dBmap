# SP Observation

`ReportColumns` maps the existing SQLite report fields, and `ReportStore`
handles insertion, duplicate delivery, conflicting sequence detection,
snapshot pagination, counting, and age-based deletion in the consumer's
transaction. The consumer authorizes the source, validates the protocol
envelope, and provides an opaque JSON payload. SP does not interpret it.

The delivery key is device ID plus sequence number. The lifecycle key is
device ID plus Observation ID. A consumer preserving an existing API that
counts globally distinct Observation IDs can request that count explicitly.

The Clean Consumer test installs the built wheel and uses a disposable
non-acoustic sensor database.
