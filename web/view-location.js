/**
 * View URL for the Web application.
 * The event query belongs to the Events view. Other query parameters stay.
 */
(function (global) {
  function dbmapViewLocation(currentHref, tab, eventId) {
    const url = new URL(currentHref, "https://dbmap.local/");
    const name = String(tab || "").replace(/^#/, "");
    if (name === "events" && eventId) url.searchParams.set("event", String(eventId));
    else url.searchParams.delete("event");
    url.hash = name ? `#${name}` : "";
    return `${url.pathname}${url.search}${url.hash}`;
  }

  global.dbmapViewLocation = dbmapViewLocation;
})(typeof window !== "undefined" ? window : globalThis);
