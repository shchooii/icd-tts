"""Synchronous client for one isolated, CPU-only reference MCP process."""

import sys
from contextlib import ExitStack
from pathlib import Path

from anyio.from_thread import start_blocking_portal
from mcp import Client as MCPClient
from mcp import StdioServerParameters


class ToolError(RuntimeError):
    """An MCP tool execution error, distinct from an empty or unknown entry."""


class Client:
    def __init__(self, root, tokenizer):
        self.assets = str(Path(root).resolve())
        self.tokenizer = str(Path(tokenizer).resolve())

    def __enter__(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-B",
                "-u",
                "-m",
                "icd_mcp.blocks.serve",
                "--assets",
                self.assets,
                "--tokenizer",
                self.tokenizer,
            ],
            cwd=str(Path(__file__).resolve().parents[2]),
            env=dict(
                CUDA_VISIBLE_DEVICES="",
                TOKENIZERS_PARALLELISM="false",
                PYTHONHASHSEED="0",
                LANG="C.UTF-8",
                HF_HUB_OFFLINE="1",
            ),
        )
        with ExitStack() as stack:
            self._portal = stack.enter_context(start_blocking_portal())
            connection = MCPClient(params, cache=None)
            self._session = stack.enter_context(self._portal.wrap_async_context_manager(connection))
            self.protocol = self._session.protocol_version
            listing = self._portal.call(self._session.list_tools)
            self.schemas = {tool.name: tool.input_schema for tool in listing.tools}
            if set(self.schemas) != {"check", "index", "hierarchy", "read_rule", "titles", "guideline"}:
                raise RuntimeError("Unexpected MCP reference tool listing")
            self._stack = stack.pop_all()
        return self

    def call(self, name, **kwargs):
        result = self._portal.call(self._session.call_tool, name, kwargs)
        if result.is_error:
            message = " ".join(getattr(block, "text", "") for block in result.content)
            raise ToolError(f"{name} failed: {message}")
        if not isinstance(result.structured_content, dict):
            raise ToolError(f"{name} returned no structured object")
        return result.structured_content

    def __exit__(self, *_):
        self._stack.close()
