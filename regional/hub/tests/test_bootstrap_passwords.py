from unittest.mock import Mock

import pytest
from app.config import settings
from app.security import bootstrap_accounts


@pytest.mark.parametrize("field,password", [
    ("bootstrap_admin_password", "replace-with-a-long-unique-admin-password"),
    ("bootstrap_member_1_password", "replace-with-a-long-unique-member-password"),
    ("bootstrap_member_2_password", "replace-with-another-long-unique-password"),
    ("bootstrap_member_2_password", "replace-with-a-long-unique-admin-password"),
    ("bootstrap_admin_password", "too-short"),
])
def test_bootstrap_rejects_examples_and_short_passwords_before_database_access(
    monkeypatch, field, password,
):
    monkeypatch.setattr(settings, field, password)
    db = Mock()
    with pytest.raises(RuntimeError, match="Regional bootstrap") as caught:
        bootstrap_accounts(db)
    assert password not in str(caught.value)
    assert db.mock_calls == []
