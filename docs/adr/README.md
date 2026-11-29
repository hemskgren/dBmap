# Architecture Decision Records

ADRs record durable architectural choices for this repository.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](./0001-sensor-platform-architecture.md) | Shared Sensor Platform architecture | Accepted |
| [0002](./0002-audio-and-candidate-engine.md) | Audio Engine and Candidate Engine | Proposed |
| [0003](./0003-critical-observation-path-and-shared-evidence.md) | Critical Observation Path and shared acoustic evidence | Proposed |
| [0004](./0004-sensor-platform-server-architecture.md) | Sensor Platform Server Architecture and Product Independence | Accepted |

Companion overviews:

- [Sensor Platform architecture](../sensor-platform-architecture.md)
- [Firmware Map](../firmware-map/README.md) (composition / capacity index; does not replace source config)
- [Audio Engine and Candidate Engine design](../architecture/audio-and-candidate-engine.md) (AE/CE v1 plus minimal module/workflow; full Engine Runtime is not this ADR)
- [Sensor Platform connectivity recovery](../architecture/sensor-platform-connectivity-recovery.md) (proposal only; Wi-Fi / MQTT stall review, not an accepted ADR)
