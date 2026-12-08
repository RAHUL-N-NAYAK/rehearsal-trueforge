import sys

_COLOR = sys.stdout.isatty()


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _COLOR else s


def step(n, title):
    print("\n" + _c("1;36", f"[{n}] {title}"))


def info(msg):
    print(f"    {msg}")


def ok(msg):
    print(_c("32", f"  ✔ {msg}"))


def fail(msg):
    print(_c("31", f"  ✘ {msg}"))


def warn(msg):
    print(_c("33", f"  ! {msg}"))


def box(title, body):
    width = max(len(l) for l in body.splitlines() + [title]) + 2
    print("  ┌" + "─" * width + "┐")
    print("  │ " + _c("1", title.ljust(width - 1)) + "│")
    print("  ├" + "─" * width + "┤")
    for l in body.splitlines():
        print("  │ " + l.ljust(width - 1) + "│")
    print("  └" + "─" * width + "┘")


def banner(text):
    print("\n" + _c("1;35", "═" * 70))
    print(_c("1;35", "  " + text))
    print(_c("1;35", "═" * 70))
