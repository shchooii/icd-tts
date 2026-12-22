"""Isolated public-reference endpoint for the six read-only effects-study lookups."""

import argparse
import os

from mcp.server import MCPServer

from .cm_settings import SYSTEM, SYSTEM_NAME, VERSION
from .reference import Edition


def serve():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True)
    parser.add_argument("--tokenizer", required=True)
    args = parser.parse_args()
    ref = Edition(args.assets, args.tokenizer)
    app = MCPServer(SYSTEM_NAME + " reference", version=VERSION, log_level="WARNING")

    def invoke(system, version, method, value):
        if (system, version) != (SYSTEM, VERSION):
            return dict(status="error", truncated=False, block=None)
        block, truncated = method(value)
        return dict(status="ok" if block else "empty", truncated=truncated, block=block or None)

    @app.tool()
    def check(system: str, version: str, code: str) -> dict[str, object]:
        """Entry block. Official category and code inclusion terms."""
        return invoke(system, version, ref.check, code)

    @app.tool()
    def read_rule(system: str, version: str, code: str) -> dict[str, object]:
        """Notes block. Applicable instructions, starting with the nearest level."""
        return invoke(system, version, ref.read_rule, code)

    @app.tool()
    def hierarchy(system: str, version: str, code: str) -> dict[str, object]:
        """Family block. The closest other billable codes in the same category."""
        return invoke(system, version, ref.hierarchy, code)

    @app.tool()
    def index(system: str, version: str, term: str) -> dict[str, object]:
        """Alphabetic Index block. Follow one see hop, retain category markers."""
        return invoke(system, version, ref.index, term)

    @app.tool()
    def guideline(system: str, version: str, term: str) -> dict[str, object]:
        """Guideline block. Up to two passages from the pinned inpatient guidelines."""
        return invoke(system, version, ref.guideline, term)

    @app.tool()
    def titles(system: str, version: str, term: str) -> dict[str, object]:
        """First page of public title and inclusion expression matches."""
        return invoke(system, version, ref.titles, term)

    app.run(transport="stdio")


if __name__ == "__main__":
    serve()
