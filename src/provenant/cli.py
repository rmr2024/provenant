"""Command-line entry point.

Nothing here may print to stdout in `gateway` mode: stdout is the MCP channel to the agent.
"""

import argparse
import logging
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="provenant")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version", help="print the version")
    gw = sub.add_parser("gateway", help="run the stdio MCP gateway in front of one upstream server")
    gw.add_argument("--audit-log", default="logs/gateway.audit.jsonl", help="append-only JSONL audit log")
    gw.add_argument("upstream", nargs=argparse.REMAINDER, help="-- <command to launch the upstream server>")
    args = parser.parse_args(argv)

    if args.cmd == "version":
        from provenant import __version__

        print(__version__)
        return 0

    if args.cmd == "gateway":
        import anyio

        from provenant.gateway import run_stdio_gateway

        upstream = args.upstream[1:] if args.upstream[:1] == ["--"] else args.upstream
        if not upstream:
            parser.error("gateway needs an upstream command after --")
        logging.basicConfig(stream=sys.stderr, level=logging.INFO)
        return anyio.run(run_stdio_gateway, upstream, args.audit_log)
    return 2


if __name__ == "__main__":
    sys.exit(main())
