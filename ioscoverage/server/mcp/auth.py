"""MCP-only Bearer resolution; Web and machine credentials are never fallback identities."""
from ioscoverage.server.http.auth import RequestPrincipal


def resolve(config, headers):
    """Revalidates the persistent credential and account on every protocol request."""
    values = headers.get_all('Authorization') or []
    if len(values) != 1 or not values[0].startswith('Bearer ') or config.mcp_token_store is None:
        return None
    user = config.mcp_token_store.resolve(values[0][7:])
    if user is None:
        return None
    return (RequestPrincipal('mcp_user', user_id=user['id'], username=user['username'],
                             role=user['role'], scopes=user['scopes']), user['token_sha256'])
