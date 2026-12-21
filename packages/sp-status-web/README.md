# SP operation feedback

Use `SPStatus.show(root, severity, message)` for new and updated Sensor Platform Web operation feedback. The host owns the context and supplies a dedicated status element adjacent to the operation.

Severity values are `info`, `success`, `warning`, `error` and `progress`. Completed messages have a Dismiss button; progress messages remain until the operation completes or is superseded. Errors use alert semantics and long technical detail remains readable. Use `SPStatus.responseError(response, body)` for HTTP failures to retain safe error details, codes and request identifiers when supplied.

Keep status roots independent from resource summaries, polling, data loading and pagination. A subsequent operation in the same context may replace its feedback. Background refresh or sub-tab navigation must preserve it. Clear private feedback on session termination. Never include credentials or provisioning secrets.

The component uses browser DOM and CSS only. It has no Hub, product, authentication or network dependency.
