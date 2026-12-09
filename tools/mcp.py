"""mcp_status: which configured MCP servers are connected, and why one is not.

The servers themselves (and their tools, named mcp_<server>_<tool>) come from config.json through bin/mcp_client.py;
this is only the model's way to look when tools it expected are missing. Errors are our own short messages, never a
server's raw output.
"""
import mcp_client
from tool_api import schema


def mcp_status(args, ctx):
    rows = mcp_client.status(ctx.paths)
    return rows or "no MCP servers are configured (the owner adds them under `mcp.servers` in config.json)"


SURFACE = "harness"
TOOLS = {
    "mcp_status": (mcp_status, "List the MCP servers Argus is configured for: connected or failed, how many tools each has, "
                   "and the reason when one is down. Use it when an mcp_* tool you expected is missing.",
                   schema({})),
}
