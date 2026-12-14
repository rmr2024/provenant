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
    gw.add_argument(
        "--policy",
        nargs="?",
        const="default",
        default=None,
        help="enable the L1 taint/policy engine; a YAML policy file, or no value for the built-in default",
    )
    task = gw.add_mutually_exclusive_group()
    task.add_argument("--task", default=None, help="the user's task (the only text labelled as user input)")
    task.add_argument("--task-file", default=None, help="read the user's task from this file")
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
        interceptor = None
        if args.policy is not None or args.task is not None or args.task_file is not None:
            from pathlib import Path

            from provenant.gateway.policy import PolicyInterceptor
            from provenant.policy import Policy

            policy = Policy.load(None if args.policy in (None, "default") else args.policy)
            user_task = Path(args.task_file).read_text(encoding="utf-8") if args.task_file else args.task
            if not user_task:
                logging.getLogger("provenant").warning(
                    "policy enabled without --task: every high-risk call will be outside the task"
                )
            interceptor = PolicyInterceptor(policy, user_task)
        return anyio.run(run_stdio_gateway, upstream, args.audit_log, interceptor)
    return 2


if __name__ == "__main__":
    sys.exit(main())
