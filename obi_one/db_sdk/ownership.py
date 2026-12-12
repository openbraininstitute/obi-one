"""Who the client is, and whether it owns an entity.

entitysdk has no accessor for the current user yet; :func:`current_user_id` reads it
from the client's token until it does.
"""

import base64
import binascii
import json
from uuid import UUID

from entitysdk import Client
from entitysdk.models.entity import Entity


def current_user_id(client: Client) -> UUID:
    """Keycloak subject of the client's token: the ``id`` of entities' ``created_by``.

    entitycore has no endpoint returning the current user, so the token's ``sub`` claim
    is read (without verifying the token; entitycore does that on every request).

    Raises ValueError when the token is not a JWT with a ``sub`` claim.
    """
    token = client._token_manager.get_token()  # ruff: ignore[private-member-access]
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return UUID(claims["sub"])
    except (IndexError, binascii.Error, UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
        msg = "The client's token is not a JWT with a 'sub' claim; cannot tell who the user is."
        raise ValueError(msg) from e


def owned_by(entity: Entity, *, user_id: UUID, project_id: UUID | None) -> bool:
    """Whether ``entity`` is private, in ``project_id`` and created by ``user_id``.

    Only then may a task change it: entitycore lets any project member update a private
    entity, but only its creator (or a project admin) replace its assets, and nobody but
    service maintainers update public ones. Admins and maintainers are not special-cased.
    """
    created_by = entity.created_by
    return (
        not entity.authorized_public
        and project_id is not None
        and entity.authorized_project_id == project_id
        and created_by is not None
        and created_by.id == user_id
    )
