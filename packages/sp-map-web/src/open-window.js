(() => {
  const name = "dbmap-map";
  const features = [
    "popup=yes", "location=no", "toolbar=no", "menubar=no",
    "directories=no", "status=no", "width=1100", "height=820",
    "resizable=yes", "scrollbars=yes",
  ].join(",");
  let popup;

  window.openSPMapWindow = (url) => {
    const target = new URL(url, window.location.href);
    if (target.origin !== window.location.origin) return null;
    try {
      if (popup && !popup.closed && popup.location.href === target.href) {
        popup.focus();
        return popup;
      }
    } catch (_error) {
      // The named window may have navigated to another origin.
    }
    popup = window.open(target.href, name, features);
    if (popup) popup.focus();
    return popup;
  };
})();
