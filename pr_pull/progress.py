"""Tiny progress bar on stderr. A bar redraws in place on a terminal, else prints a line per quarter."""
import sys


def track(items, label, width=24):
    items = list(items)
    total, tty = len(items), sys.stderr.isatty()
    last = -1

    def draw(n):
        nonlocal last
        pct = 100 * n // total if total else 100
        if tty:
            fill = width * n // total if total else width
            sys.stderr.write(f"\r  {label} [{'#' * fill}{'-' * (width - fill)}] {n}/{total}")
            sys.stderr.flush()
        elif pct // 25 != last // 25 or n == total:
            sys.stderr.write(f"  {label}: {n}/{total}\n")
        last = pct

    if total:
        draw(0)
    for n, item in enumerate(items, start=1):
        yield item
        draw(n)
    if tty and total:
        sys.stderr.write("\n")
