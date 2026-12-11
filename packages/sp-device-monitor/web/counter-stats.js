/** Reusable display for host-projected cumulative device counters. */
(function (global) {
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function createSPCounterStats({
    root, title, description, counters, startedAt, updatedAt, aggregations = [],
    labels = {}, emptyMessage = "No counter sample has been received.",
    deviceReported = false, additionalDescription = "",
  }) {
    root.replaceChildren();
    root.append(el("h4", title));
    const explanations = [description];
    if (deviceReported) {
      explanations.push("Unreported increments may be lost on device restart.");
    }
    explanations.push(additionalDescription);
    const explanation = explanations.filter(Boolean).join(" ");
    if (explanation) root.append(el("p", explanation, "notice"));

    if (startedAt || updatedAt) {
      const timestamps = el("dl", undefined, "meta");
      if (startedAt) timestamps.append(el("dt", "Started"), el("dd", startedAt));
      if (updatedAt) timestamps.append(el("dt", "Updated"), el("dd", updatedAt));
      root.append(timestamps);
    }

    if (counters === null || typeof counters !== "object") {
      root.append(el("p", emptyMessage, "notice"));
    } else {
      const values = el("dl", undefined, "meta");
      for (const [name, value] of Object.entries(counters)) {
        values.append(el("dt", labels[name] || name), el("dd", String(value)));
      }
      root.append(values);
    }

    if (!aggregations.length) return;
    const history = el("details");
    history.append(el("summary", "Recent buckets"));
    for (const window of aggregations) {
      const section = el("section");
      section.append(el(
        "h5",
        `${window.resolution_seconds}s buckets · ${window.retention_seconds}s retained`,
      ));
      if (window.buckets.length) {
        const rows = window.buckets.map(({start, counters: bucketCounters}) => ({
          start,
          ...bucketCounters,
        }));
        section.append(el("pre", JSON.stringify(rows, null, 2)));
      } else {
        section.append(el("p", "No buckets in this window.", "notice"));
      }
      history.append(section);
    }
    root.append(history);
  }

  global.createSPCounterStats = createSPCounterStats;
})(typeof window !== "undefined" ? window : globalThis);
