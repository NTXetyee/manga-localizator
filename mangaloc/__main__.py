"""python -m mangaloc [serve|mcp]"""

from __future__ import annotations

import argparse
import os
import webbrowser


def main() -> None:
    ap = argparse.ArgumentParser(prog="mangaloc", description="Manga Localizator")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the web app (default)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--home", help="workspace folder (default ./workspace)")
    s.add_argument("--open", action="store_true", help="open the browser")
    m = sub.add_parser("mcp", help="run the MCP server over stdio (for Claude Desktop etc.)")
    m.add_argument("--home", help="workspace folder (default ./workspace)")
    args = ap.parse_args()

    if getattr(args, "home", None):
        os.environ["MANGALOC_HOME"] = args.home

    if args.cmd == "mcp":
        from .mcp_server import run_stdio

        run_stdio()
        return

    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8765)
    os.environ.setdefault("MANGALOC_MCP_URL", f"http://127.0.0.1:{port}/mcp")
    import uvicorn

    from .server import app

    url = f"http://{host}:{port}"
    print(f"Manga Localizator running at {url}  (MCP endpoint: {url}/mcp)")
    if getattr(args, "open", False):
        webbrowser.open(url)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
