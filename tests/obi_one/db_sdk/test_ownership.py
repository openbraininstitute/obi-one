import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from obi_one.db_sdk.ownership import current_user_id, owned_by

USER, COLLEAGUE, PROJECT = uuid4(), uuid4(), uuid4()


def client_with_token(token):
    client = MagicMock()
    client._token_manager.get_token.return_value = token
    return client


def token_for(claims):
    """An unsigned JWT carrying ``claims``."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
    return f"header.{payload.decode()}.signature"


def owned_entity(**changes):
    return SimpleNamespace(
        **{
            "authorized_public": False,
            "authorized_project_id": PROJECT,
            "created_by": SimpleNamespace(id=USER),
            **changes,
        }
    )


def test_current_user_id_reads_the_token_subject():
    assert current_user_id(client_with_token(token_for({"sub": str(USER)}))) == USER


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        "header.!!!.signature",
        token_for({"name": "no sub"}),
        token_for({"sub": "not-a-uuid"}),
    ],
)
def test_current_user_id_needs_a_jwt_with_a_subject(token):
    with pytest.raises(ValueError, match="not a JWT with a 'sub' claim"):
        current_user_id(client_with_token(token))


@pytest.mark.parametrize(
    ("changes", "owned"),
    [
        ({}, True),
        ({"authorized_public": True}, False),
        ({"authorized_project_id": uuid4()}, False),
        ({"created_by": SimpleNamespace(id=COLLEAGUE)}, False),
        ({"created_by": None}, False),
    ],
)
def test_owned_by(changes, owned):
    assert owned_by(owned_entity(**changes), user_id=USER, project_id=PROJECT) is owned


def test_owned_by_needs_a_project():
    assert not owned_by(owned_entity(), user_id=USER, project_id=None)
