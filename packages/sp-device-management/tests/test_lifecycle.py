"""Lifecycle coordination without a product host or broker."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sensor_platform.device_management.lifecycle import (
    LifecycleBrokerCompensationError,
    apply_administrative_lifecycle,
    reconcile_administrative_lifecycle,
)


class SecurityError(Exception):
    pass


class Session:
    def __init__(self) -> None:
        self.committed = 0
        self.rolled_back = 0
        self.fail_commit = False

    def commit(self) -> None:
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1


def _device(state: str = "active"):
    return SimpleNamespace(node_id="OUT-1", node_type="output", lifecycle_state=state)


def _apply(device, requested, session, *, mqtt=True, boundaries=None, security=None, restore=None):
    boundaries = [] if boundaries is None else boundaries
    security = [] if security is None else security

    def record_boundary(_db, **kwargs):
        boundaries.append(kwargs)

    def set_security(_device_type, _device_id, *, active):
        security.append(active)

    def restore_security(_device_type, _device_id, *, active):
        if restore is not None:
            return restore(active)
        return True

    apply_administrative_lifecycle(
        session,
        device,
        requested,
        actor="local-admin",
        mqtt_enabled=mqtt,
        record_boundary=record_boundary,
        set_security_active=set_security,
        restore_security=restore_security,
        security_error=SecurityError,
        now=datetime(2026, 6, 1, tzinfo=UTC),
    )
    return boundaries, security


def test_repeated_disable_does_not_record_a_second_boundary() -> None:
    device = _device()
    session = Session()
    boundaries = []
    security = []
    _apply(device, "deactivated", session, boundaries=boundaries, security=security)
    _apply(device, "deactivated", session, boundaries=boundaries, security=security)
    assert boundaries == [
        {
            "node_id": "OUT-1",
            "new_lifecycle": "deactivated",
            "at": datetime(2026, 6, 1, tzinfo=UTC),
            "actor": "local-admin",
        }
    ]
    assert security == [False, False]
    assert device.lifecycle_state == "deactivated"
    assert session.committed == 2


def test_failed_commit_after_suspension_confirms_restore() -> None:
    device = _device()
    session = Session()
    session.fail_commit = True
    restored = []

    def restore(active):
        restored.append(active)
        return True

    with pytest.raises(LifecycleBrokerCompensationError, match="restored and confirmed") as caught:
        _apply(device, "deactivated", session, restore=restore)
    assert caught.value.confirmed is True
    assert caught.value.persisted_lifecycle == "active"
    assert restored == [True]
    assert session.rolled_back == 1


def test_unconfirmed_compensation_is_explicit() -> None:
    device = _device()
    session = Session()
    session.fail_commit = True

    def restore(_active):
        raise SecurityError("restore failed")

    with pytest.raises(LifecycleBrokerCompensationError, match="could not be confirmed") as caught:
        _apply(device, "deactivated", session, restore=restore)
    assert "restored and confirmed" not in str(caught.value)
    assert caught.value.confirmed is False


def test_enable_broker_failure_still_commits() -> None:
    device = _device("deactivated")
    session = Session()

    def set_security(_device_type, _device_id, *, active):
        if active:
            raise SecurityError("enable failed")

    with pytest.raises(SecurityError):
        apply_administrative_lifecycle(
            session,
            device,
            "active",
            actor=None,
            mqtt_enabled=True,
            record_boundary=lambda *_args, **_kwargs: None,
            set_security_active=set_security,
            restore_security=lambda *_args, **_kwargs: True,
            security_error=SecurityError,
            now=datetime(2026, 6, 1, tzinfo=UTC),
        )
    assert session.committed == 1
    assert device.lifecycle_state == "active"


def test_invalid_lifecycle_is_rejected_before_broker_or_commit() -> None:
    device = _device()
    session = Session()
    with pytest.raises(ValueError, match="active or deactivated"):
        _apply(device, "retired", session)
    assert session.committed == 0
    assert device.lifecycle_state == "active"


def test_startup_reconciliation_restores_then_leaves_a_match() -> None:
    device = _device()
    seen = {"aligned": False}

    def matches(_device_type, device_id, *, active):
        assert device_id == "OUT-1"
        assert active is True
        return seen["aligned"]

    def restore(_device_type, device_id, *, active):
        assert active is True
        seen["aligned"] = True
        return True

    first = reconcile_administrative_lifecycle(
        [device], matches=matches, restore=restore, security_error=SecurityError
    )
    second = reconcile_administrative_lifecycle(
        [device], matches=matches, restore=restore, security_error=SecurityError
    )
    assert first == [{"node_id": "OUT-1", "action": "restored", "confirmed": True}]
    assert second == [{"node_id": "OUT-1", "action": "unchanged", "confirmed": True}]


def test_unreadable_broker_is_not_changed() -> None:
    device = _device()

    def restore(*_args, **_kwargs):
        raise AssertionError("unconfirmed broker state must not be changed")

    result = reconcile_administrative_lifecycle(
        [device],
        matches=lambda *_args, **_kwargs: None,
        restore=restore,
        security_error=SecurityError,
    )
    assert result == [{"node_id": "OUT-1", "action": "unconfirmed", "confirmed": False}]
