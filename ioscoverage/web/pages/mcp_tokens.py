"""Data-free MCP credential management shell."""
from ioscoverage.web.assets import render_document


def render_mcp_tokens_page():
    """Renders fixed assets without accessing credentials or storage."""
    return render_document('mcp_tokens')
