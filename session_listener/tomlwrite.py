"""Minimal TOML writer for our own files (strings, numbers, bools, lists of strings, one level of tables)."""
from __future__ import annotations

_ESC = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r"}


def _esc(c: str) -> str:
    """TOML basic-string escaping; other control characters are illegal raw, so use \\uXXXX."""
    if c in _ESC:
        return _ESC[c]
    if ord(c) < 0x20 or ord(c) == 0x7F:
        return f"\\u{ord(c):04x}"
    return c


def _s(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return '"' + "".join(_esc(c) for c in v) + '"'
    if isinstance(v, (list, tuple)):
        if not v:
            return "[]"
        return "[\n" + "".join(f"    {_s(x)},\n" for x in v) + "]"
    raise TypeError(f"unsupported TOML value {v!r}")


def dumps(data: dict, header: str = "", comments: dict[str, str] | None = None) -> str:
    comments = comments or {}
    out = [header.rstrip() + "\n"] if header else []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in data.items() if isinstance(v, dict)}
    for k, v in scalars.items():
        if k in comments:
            out.append(f"\n# {comments[k]}\n")
        out.append(f"{k} = {_s(v)}\n")
    for name, table in tables.items():
        out.append(f"\n# {comments[name]}\n" if name in comments else "\n")
        out.append(f"[{name}]\n")
        for k, v in table.items():
            out.append(f"{_s(str(k))} = {_s(v)}\n")
    return "".join(out)
