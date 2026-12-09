"""Installed SP Security identity. Missing build metadata stays absent."""

import re
from importlib.metadata import PackageNotFoundError, version

_REVISION = re.compile(r"^[0-9a-f]{64}$")
_APPLICATION = re.compile(r"^[0-9a-f]{40}$")


def package_version() -> str | None:
    try:
        value = version("sp-security")
    except PackageNotFoundError:
        return None
    return value or None


def content_revision() -> str | None:
    try:
        from .build_info import CONTENT_REVISION
    except ImportError:
        return None
    if isinstance(CONTENT_REVISION, str) and _REVISION.fullmatch(CONTENT_REVISION):
        return CONTENT_REVISION
    return None


def application_revision(value: str | None) -> str | None:
    if value and _APPLICATION.fullmatch(value):
        return value
    return None


def build_fields(application: str | None = None) -> dict[str, str | None]:
    return {
        "sp_security_version": package_version(),
        "sp_security_revision": content_revision(),
        "sp_security_web_revision": None,
        "application_revision": application_revision(application),
    }
