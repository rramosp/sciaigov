"""Authentication (GitHub OAuth, PATs, dev persona switcher) and RBAC helpers."""

from sciaigov.auth.security import (
    create_session_token,
    decode_session_token,
    generate_api_token,
    get_current_user_optional,
    hash_api_token,
    require_community_role,
    require_platform_admin,
    require_user,
    user_can_access_community,
)

__all__ = [
    "create_session_token",
    "decode_session_token",
    "generate_api_token",
    "get_current_user_optional",
    "hash_api_token",
    "require_community_role",
    "require_platform_admin",
    "require_user",
    "user_can_access_community",
]
