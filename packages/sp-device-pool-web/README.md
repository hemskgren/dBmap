# SP Device Pool Web

`src/pool.js` renders Local Hub device ID pool ranges and their initial
planning suffix. The host provides its authenticated request function and the
selected Local Hub ID. Pool ranges are planning records; this component does
not allocate or register device IDs.

The host retains authentication and session lifecycle. Mutations are exposed
only when the host opens the view in editable mode, and the Regional API still
enforces authorization. Operation messages use `sp-status-web` when available.
`src/pool.css` contains the component styles.
