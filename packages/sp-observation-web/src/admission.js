/** Reusable retrieval and presentation for server-measured admissions. */
(function (global) {
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function createSPObservationAdmissionStatistics(options) {
    const {
      root, nodeId, request, description, labels = {}, statistics,
    } = options;
    const hasSuppliedStatistics = Object.hasOwn(options, "statistics");
    const status = el("p", "Loading admission statistics…", "notice");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    const content = el("div");
    const refresh = el("button", "Retry", "secondary");
    refresh.type = "button";
    refresh.hidden = true;
    root.append(el("h4", "Server-measured admission"));
    if (description) root.append(el("p", description, "notice"));
    root.append(el(
      "p",
      "Received reports are classified as accepted, duplicate or rejected. Admission counters are independent of report retention.",
      "notice",
    ));
    root.append(status, refresh, content);

    async function load() {
      status.textContent = "Loading admission statistics…";
      status.className = "notice";
      refresh.hidden = true;
      content.replaceChildren();
      try {
        const path = `/api/v1/observations/components/reports/${encodeURIComponent(nodeId)}/admission`;
        const payload = hasSuppliedStatistics
          ? statistics
          : await request(path);
        if (
          !payload || typeof payload !== "object"
          || !("server_measured" in payload)
          || !Array.isArray(payload.aggregations)
        ) {
          throw new Error("The admission statistics response was invalid.");
        }
        status.textContent = "";
        status.hidden = true;
        const aggregations = payload.aggregations.map((window) => ({
          resolution_seconds: window.resolution_seconds,
          retention_seconds: window.retention_seconds,
          buckets: (window.buckets || [])
            .filter((bucket) => bucket.server_measured !== null)
            .map((bucket) => ({
              start: bucket.start,
              counters: bucket.server_measured,
            })),
        }));
        global.createSPCounterStats({
          root: content,
          title: "Lifetime admission totals",
          description: "",
          counters: payload.server_measured,
          startedAt: payload.started_at,
          updatedAt: payload.updated_at,
          aggregations,
          labels,
          emptyMessage: "No admission reports have been recorded.",
        });
      } catch (error) {
        content.replaceChildren();
        status.textContent = `Admission statistics unavailable: ${error.message}`;
        status.className = "notice error";
        status.hidden = false;
        refresh.hidden = !request;
      }
    }

    refresh.addEventListener("click", load);
    const initialLoad = load();
    return {load, initialLoad};
  }

  global.createSPObservationAdmissionStatistics = createSPObservationAdmissionStatistics;
})(typeof window !== "undefined" ? window : globalThis);
