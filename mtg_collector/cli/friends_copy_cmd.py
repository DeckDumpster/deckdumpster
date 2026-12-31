"""mtg friends-copy run|check|compare: the materializer's side of the site (db/friends_copy.py)."""

import sys

from mtg_collector.db import friends_copy


def register(subparsers):
    p = subparsers.add_parser("friends-copy", help="Friends' cards: the copies the materializer keeps")
    sub = p.add_subparsers(dest="friends_copy_command", metavar="<subcommand>")
    sub.add_parser("run", help="Set up the logs, then run the materializer").set_defaults(
        func=lambda args: friends_copy.run())
    sub.add_parser("check", help="Judge the metrics reply on stdin (deploy/materializer-check.sh)"
                   ).set_defaults(func=run_check)
    sub.add_parser("compare", help="Compare every copy with its source; fail on a difference"
                   ).set_defaults(func=run_compare)
    p.set_defaults(func=lambda args: p.print_help())


def run_check(args):
    problems = friends_copy.check(sys.stdin.read())
    for line in problems:
        print(f"friends-copy: {line}", file=sys.stderr)
    if problems:
        sys.exit(1)


def run_compare(args):
    results = friends_copy.compare_copies()
    for result in results:
        print(result)
    print(f"friends-copy: {len(results)} compared, {sum(not r.ok for r in results)} differ")
    if not all(r.ok for r in results):
        sys.exit(1)
