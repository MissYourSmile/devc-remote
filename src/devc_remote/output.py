"""Output helpers: human tables, key/value blocks, and stable JSON."""

from __future__ import annotations

import json
import sys
from typing import Any, Iterable, Sequence, TextIO


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def render_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    data = [["" if cell is None else str(cell) for cell in row] for row in rows]
    widths = [len(h) for h in headers]
    for row in data:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], len(cell))
    lines = []
    header = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    lines.append(header.rstrip())
    for row in data:
        line = "  ".join(
            (row[i] if i < len(row) else "").ljust(widths[i]) for i in range(len(headers))
        )
        lines.append(line.rstrip())
    return "\n".join(lines)


def render_kv(pairs: Sequence[tuple[str, Any]]) -> str:
    if not pairs:
        return ""
    width = max(len(key) for key, _ in pairs)
    return "\n".join(
        f"{key.ljust(width)}  {'' if value is None else value}" for key, value in pairs
    )


class Reporter:
    def __init__(
        self,
        *,
        json_mode: bool = False,
        verbose: int = 0,
        no_color: bool = False,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self.json_mode = json_mode
        self.verbose = verbose
        self.no_color = no_color
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr

    def result(self, value: Any) -> None:
        if self.json_mode:
            self.stdout.write(dumps(value) + "\n")
        else:
            self.stdout.write(_human(value) + "\n")
        self.stdout.flush()

    def json(self, value: Any) -> None:
        self.stdout.write(dumps(value) + "\n")
        self.stdout.flush()

    def out(self, text: str = "") -> None:
        self.stdout.write(text + "\n")
        self.stdout.flush()

    def info(self, text: str) -> None:
        self.stderr.write(text + "\n")
        self.stderr.flush()

    def warn(self, text: str) -> None:
        self.stderr.write(f"warning: {text}\n")
        self.stderr.flush()

    def error(self, text: str) -> None:
        self.stderr.write(text + "\n")
        self.stderr.flush()

    def debug(self, text: str) -> None:
        if self.verbose:
            self.info(text)


def _human(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return render_kv(list(value.items()))
    return str(value)
