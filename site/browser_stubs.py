"""Stand-ins for the two packages the browser build does not ship. Only the import has to work:

- yaml: config.py imports it to read config/policy.yaml. The page gets the same values as JSON instead
  (browser_demo.policy_from_dict), so the stub refuses to parse anything.
- mcp: mcp_actions.py imports it to serve its tools over MCP. The page calls the same ActionTools methods directly
  (ApprovalStore.approve passes them the single-use token), so no MCP server is ever built.

api/tests/test_static_site.py runs the engine in CPython (real packages) and in Pyodide (these stubs) and requires
identical results.
"""

import sys
import types


def install() -> None:
    if "yaml" not in sys.modules:
        yaml = types.ModuleType("yaml")

        def safe_load(*args, **kwargs):
            raise RuntimeError("the browser build has no YAML parser; the policy comes from tickets.json")

        yaml.safe_load = safe_load
        sys.modules["yaml"] = yaml
    if "mcp" not in sys.modules:
        class ToolAnnotations:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        class MCPServer:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("the browser build serves no MCP tools")

        mods = {name: types.ModuleType(name) for name in ("mcp", "mcp.server", "mcp.server.mcpserver", "mcp.types")}
        mods["mcp.server.mcpserver"].MCPServer = MCPServer
        mods["mcp.types"].ToolAnnotations = ToolAnnotations
        sys.modules.update(mods)
