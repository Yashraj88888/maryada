import ast
from pathlib import Path


def test_core_has_no_transport_or_institution_imports() -> None:
    blocked = {
        "anthropic",
        "boto3",
        "httpx",
        "httpx2",
        "mcp",
        "sqlite3",
        "socket",
        "starlette",
        "subprocess",
        "uvicorn",
        "maryada_mcp.adapters",
        "maryada_mcp.gateway",
    }
    for source in Path("maryada_mcp/core").glob("*.py"):
        nodes = ast.walk(ast.parse(source.read_text()))
        for node in nodes:
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                names = [node.module]
            else:
                continue
            assert not any(
                name == item or name.startswith(item + ".") for name in names for item in blocked
            ), source
