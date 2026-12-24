"""Single-corpus, read-only local service over standard input and output."""

import json
import sys
from types import SimpleNamespace

if __package__:
    from . import context
else:
    import context

MODES = ("literal", "bm25", "semantic", "hybrid")
DEFAULTS = {"context": "bm25", "search": "literal", "serve": "hybrid"}
# Bound each input frame, including malformed data, without closing the stream.
MAX_LINE = 65536
FIELDS = {
    "command": str,
    "query": str,
    "mode": str,
    "limit": int,
    "budget": int,
    "encoding": str,
    "evidence": str,
    "expand": list,
    "edition": str,
    "dedupe": bool,
}


def validate(args):
    """Apply the same defaults and option constraints as the one-shot CLI."""
    if args.mode is None:
        args.mode = DEFAULTS[args.command]
    if args.mode not in MODES:
        raise ValueError("Unknown search mode")
    if args.command != "search" and args.budget < 1:
        raise ValueError("Provide a positive --budget")
    if args.command != "serve":
        if args.limit is None:
            args.limit = 5 if args.command == "context" else 20
        if not args.query.strip():
            raise ValueError("Provide a non-empty query")
    if args.limit is not None and args.limit < 1:
        raise ValueError("Provide a positive limit")
    if args.expand and args.mode == "literal":
        raise ValueError("--expand requires a ranked mode")
    if args.mode in {"semantic", "hybrid"} and (
        len(args.expand) > 7 or any(not x.strip() for x in args.expand)
    ):
        raise ValueError("Use at most seven non-empty semantic expansions")
    if (args.dedupe or args.edition is not None) and args.mode == "literal":
        raise ValueError("--dedupe and --edition require a ranked mode")
    if args.edition is not None and not args.edition.strip():
        raise ValueError("Provide a non-empty edition")


def request(defaults, data):
    # Never accept paths, visibility changes, build operations or arbitrary CLI arguments.
    if not isinstance(data, dict) or "query" not in data:
        raise ValueError("Expected an object with a query")
    if any(k not in FIELDS or type(v) is not FIELDS[k] for k, v in data.items()):
        raise ValueError("Unsupported request field or incorrect type")
    if any(not isinstance(q, str) for q in data.get("expand", [])):
        raise ValueError("expand must be a list of strings")
    command = data.get("command", "context")
    if command not in {"context", "search"}:
        raise ValueError("Use context or search")
    if command == "search" and {"budget", "encoding", "evidence"}.intersection(data):
        raise ValueError("Budget, encoding and evidence require context")
    if "evidence" in data and data["evidence"] not in ("auto", "off"):
        raise ValueError("Unknown evidence policy")
    if "encoding" in data and data["encoding"] not in ("bytes", "auto", *context.VOCABS):
        raise ValueError("Unknown encoding")
    args = SimpleNamespace(**{**vars(defaults), **data, "command": command})
    validate(args)
    return args


def frames(stream):
    while True:
        line = stream.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE:
            while line and not line.endswith("\n"):
                line = stream.readline(MAX_LINE + 1)
            yield None
        else:
            yield line


def run(defaults, execute):
    interactive = defaults.interactive
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="surrogateescape")
    print(
        "Ready. Enter a question or /quit." if interactive else "Ready.",
        file=sys.stderr,
        flush=True,
    )
    try:
        for line in frames(sys.stdin):
            if interactive and line is not None:
                if line.strip() == "/quit":
                    break
                if not line.strip():
                    continue
            try:
                if line is None:
                    raise ValueError("Request exceeds the line limit")
                data = {"query": line.rstrip("\r\n")} if interactive else json.loads(line)
                args = request(defaults, data)
                # Reject invalid UTF-8 or lone surrogates before invoking the tokenizer.
                for value in (args.query, args.edition or "", *args.expand):
                    value.encode("utf-8")
                lines, stats = execute(args)
                output = "".join(lines)
                reply = {"ok": True, "output": output, "stats": stats}
            except (ValueError, OSError, KeyError, RecursionError, OverflowError) as exc:
                reply = {"ok": False, "error": str(exc)}
            if not interactive:
                print(json.dumps(reply, ensure_ascii=False, separators=(",", ":")), flush=True)
            elif reply["ok"]:
                sys.stdout.write(reply["output"])
                sys.stdout.flush()
                print(json.dumps(reply["stats"]), file=sys.stderr, flush=True)
            else:
                print("corpus:", reply["error"], file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        return 130
    return 0
