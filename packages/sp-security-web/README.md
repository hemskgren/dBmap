# SP Security Web

The browser-native ES module in `src/security.js` is served from the host
application's origin. The host supplies an authenticated JSON request function
and owns authentication, navigation and branding. Publish the built file only
through an authorized distribution channel.

Pass `formatTime(date)` when the host already has a display clock. Otherwise
pass an IANA `timeZone`. The heading time is the last successful Security
refresh. Collector `last_flush` stays a separate field. Missing or unreadable
timestamps are shown as Unknown, and the words unknown and unavailable are
left unchanged.
