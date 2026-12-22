"""Ten FY2022 discovery and review tools, one client per document over stdio."""

import argparse
import json
from pathlib import Path

from mcp import types
from mcp.server import MCPServer

from .backend import ReferenceLibrary
from .common import norm, raw
from .doc_mcp import TOOLS, QueryMCP


class DiscoveryServer(MCPServer):
    def __init__(self, client):
        super().__init__(client.name, version="1.0.0", log_level="WARNING")
        self.client = client

    async def list_tools(self):
        return [types.Tool(**item) for item in TOOLS]

    async def call_tool(self, name, arguments, context=None):
        reply = self.client.call(name, arguments)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=raw(reply))],
            structuredContent=reply,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, help="Local JSON array of candidate code strings")
    args = parser.parse_args()
    codes = json.loads(args.candidates.read_bytes()) if args.candidates else []
    library = ReferenceLibrary(args.assets)
    if not isinstance(codes, list) or any(
        not isinstance(c, str) or norm(c) not in library.book for c in codes
    ):
        parser.error("Expected an array of valid FY2022 codes")
    client = QueryMCP(library.document(), "stdio", codes)
    DiscoveryServer(client).run(transport="stdio")


if __name__ == "__main__":
    main()
