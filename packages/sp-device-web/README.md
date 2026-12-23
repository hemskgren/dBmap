# SP Device Web

`src/device.js` provides the shared Devices tab structure and accessible
subtab navigation. The host supplies device data, authorization, registration,
firmware and USB operations through the existing page controls and handlers.
`src/device.css` owns the shared Devices tab presentation.

The component uses browser DOM APIs and has no Hub, product or network
dependency.
