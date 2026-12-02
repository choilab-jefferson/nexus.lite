"""Identity stamp for glab (stdlib only). Appends an attribution block to bodies."""
import os
import subprocess
import sys

_MARKER = "_Nexus Attribution_"
_BODY_VERBS = {("issue", "note"), ("issue", "create"), ("issue", "update"),
               ("mr", "create"), ("mr", "update"), ("mr", "note")}
_BODY_FLAGS = ("--message", "-m", "--description", "-d")


def stamp_body(body, env=None):
    """Append the attribution block unless already present or no agent is set."""
    env = os.environ if env is None else env
    agent = env.get("NEXUS_LITE_AGENT")
    if not agent or _MARKER in body:
        return body
    lines = [f"\n\n---\n{_MARKER}", f"- **Nexus-Agent**: `{agent}`"]
    if env.get("NEXUS_LITE_MODEL"):
        lines.append(f"- **Nexus-Model**: `{env['NEXUS_LITE_MODEL']}`")
    return body.rstrip() + "\n".join(lines) + "\n"


def stamp_args(args, env=None):
    """Return glab args with body flags stamped (body-taking verbs only)."""
    args = list(args)
    if tuple(args[:2]) not in _BODY_VERBS:
        return args
    out, i = [], 0
    while i < len(args):
        a = args[i]
        flag, eq, val = a.partition("=")
        if flag in _BODY_FLAGS and eq:
            a = f"{flag}={stamp_body(val, env)}"
        elif a in _BODY_FLAGS and i + 1 < len(args):
            out.append(a)
            i += 1
            a = stamp_body(args[i], env)
        out.append(a)
        i += 1
    return out


def main(argv=None):
    args = stamp_args(sys.argv[1:] if argv is None else argv)
    return subprocess.call(["glab", *args], env=os.environ)


if __name__ == "__main__":
    sys.exit(main())
