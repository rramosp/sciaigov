"""REST API routers for Portal, Auth, Official MCP Registry v0.1, and Webhooks."""

from sciaigov.api.auth_routes import router as auth_router
from sciaigov.api.mcp_registry import router as mcp_router
from sciaigov.api.portal_routes import router as portal_router

__all__ = ["auth_router", "mcp_router", "portal_router"]
