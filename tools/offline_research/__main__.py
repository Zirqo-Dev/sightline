"""CLI for the manual offline research tools.

  python3 -m tools.offline_research wash --in FILE
  python3 -m tools.offline_research bundle --in FILE
  python3 -m tools.offline_research pit --in FILE [--log PATH]
  python3 -m tools.offline_research rug --in FILE
"""

from __future__ import annotations

import sys

from . import bundled_launch, pit_eval, rug_auditor, wash_roundtrip

COMMANDS = {
    "wash": wash_roundtrip.main,
    "bundle": bundled_launch.main,
    "pit": pit_eval.main,
    "rug": rug_auditor.main,
}


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        sys.stdout.write(__doc__)
        return 0
    command = args[0]
    handler = COMMANDS.get(command)
    if handler is None:
        sys.stderr.write("unknown command. Use wash, bundle, pit, or rug.\n")
        return 2
    return handler(args[1:])


if __name__ == "__main__":
    sys.exit(main())
