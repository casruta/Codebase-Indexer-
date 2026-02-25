"""Entry point for running the MCP server as a module.

Usage:
    CODEBASE_INDEX_DB=/path/to/index.db python -m codebase_indexer.mcp_server
"""

from codebase_indexer.mcp_server.server import run_server

run_server()
