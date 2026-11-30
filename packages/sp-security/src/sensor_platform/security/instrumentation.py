"""Request-scoped credential attribution for ASGI applications."""

from contextvars import ContextVar
from dataclasses import dataclass

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .source import configured_proxy_peers, trusted_source
from .usage import Failure, UsageCollector, Use


@dataclass(slots=True)
class Attribution:
    credential_id: str | None = None
    generation: int | None = None
    epoch: str | None = None


_active: ContextVar[Attribution | None] = ContextVar("sp_security_attribution", default=None)


def authorize_current(
    credential_id: str | None, generation: int | None = None, epoch: str | None = None,
) -> None:
    attribution = _active.get()
    if attribution is not None and credential_id is not None:
        attribution.credential_id = credential_id
        attribution.generation = generation
        attribution.epoch = epoch


def authorize_credential(request: Request, credential_id: str) -> None:
    attribution = getattr(request.state, "sp_security_attribution", None)
    if attribution is not None:
        attribution.credential_id = credential_id


class TrackUsage:
    def __init__(self, app: ASGIApp, collector: UsageCollector, trusted_peers: frozenset[str]):
        self.app = app
        self.collector = collector
        self.trusted_peers = trusted_peers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        attribution = Attribution()
        scope.setdefault("state", {})["sp_security_attribution"] = attribution
        original_peer = scope.get("sp_security_original_peer")
        address = None
        if original_peer:
            headers = [
                value.decode("latin1") for name, value in scope["headers"]
                if name == b"x-forwarded-for"
            ]
            address = trusted_source(
                original_peer, headers, configured_proxy_peers(self.trusted_peers),
            )
        status = 0
        counted = False

        async def observe(message: Message) -> None:
            nonlocal counted, status
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            if (
                message["type"] == "http.response.body"
                and not message.get("more_body")
                and not counted
                and attribution.credential_id
                and (200 <= status < 300 or status == 304)
            ):
                self.collector.submit(Use(
                    attribution.credential_id, address, attribution.generation, attribution.epoch,
                ))
                counted = True
            elif (
                message["type"] == "http.response.body"
                and not message.get("more_body")
                and not counted
                and status in {401, 403}
            ):
                self.collector.submit(Failure(status))
                counted = True

        context = _active.set(attribution)
        try:
            await self.app(scope, receive, observe)
        finally:
            _active.reset(context)
