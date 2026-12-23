"""One disposable, resource-bounded JS runtime per render; JSON only, no host bindings."""

import sys
from pathlib import Path

import quickjs
from xstatic.pkg import moment


def render(request: str) -> str:
    context = quickjs.Context()
    context.set_memory_limit(32 * 1024 * 1024)
    context.set_time_limit(0.5)
    context.set("request", context.parse_json(request))
    context.eval((Path(moment.BASE_DIR) / "moment.min.js").read_text(encoding="utf-8"))
    context.eval(Path(__file__).with_suffix(".js").read_text(encoding="utf-8"))
    while context.execute_pending_job():
        pass
    if error := context.get("failure"):
        raise ValueError(str(error))
    return str(context.get("result"))


if __name__ == "__main__":
    try:
        sys.stdout.write(render(sys.stdin.read()))
    except (quickjs.JSException, ValueError) as exc:
        sys.exit(str(exc)[:500])
