"""Line-command grammar for the Macroni agent.

One command per line, parsed from the LLM's streamed output:

    click X Y [left|right|middle]      click at logical screen coordinates
    double X Y                         double-click
    right_click X Y                    right-click
    move X Y                           move the pointer
    drag X1 Y1 X2 Y2                   drag between two points
    scroll X Y DX DY                   scroll at a point
    type "text"                        type literal text
    press KEY                          press a named key
    hotkey KEY+KEY                     press a key combination
    wait MS                            pause milliseconds
    find_element "label"               locate a UI element by label
    click_element "id"                 click a previously found element id
    open "app"                         open or bring forward an app
    say "text"                         spoken/text reply to the user
    done "summary"                     mark the task complete
    wait_until "text"                  wait until text appears on screen

Coordinates are logical display points (the same space Macroni's click()
expects). Strings are double-quoted. Prose lines that do not start with a
known verb are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

_NUM = r"-?\d+(?:\.\d+)?"
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})

# Verbs that mutate the desktop (used by the safety gate).
MUTATING = {
    "click",
    "double",
    "right_click",
    "move",
    "drag",
    "scroll",
    "type",
    "press",
    "hotkey",
    "click_element",
    "click_text",
    "open",
}
STRING_VERBS = {"type", "say", "done", "open", "wait_until", "click_text"}
RECT_VERBS = {"drag", "scroll"}


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    source: str | None = None

    @property
    def as_written(self) -> str:
        return self.source or self.raw


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Command | Rejected


def _clean(line: str) -> str:
    s = line.translate(_SMART).strip()
    s = s.rstrip("`").strip()
    s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    return s


def _unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out, i = [], 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append(
                    {"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt)
                )
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _nums(tokens, n):
    if len(tokens) < n:
        return None
    out = []
    for t in tokens[:n]:
        if not re.fullmatch(_NUM, t):
            return None
        out.append(round(float(t)))
    return out


def _label(tail: str):
    tail = tail.strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
        return None
    return _unquote(tail)


def parse_line(line: str, *, index: int = 0):
    """Parse one line into a Command or Rejected, or None for blank/prose."""
    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    raw = s

    def bad(reason):
        return Rejected(raw=raw, reason=reason, index=index)

    # A capitalised sentence with no numbers is prose, not a command.
    if verb not in MUTATING | STRING_VERBS | {"wait", "wait_until"}:
        if m.group(1)[0].isupper() and not re.match(_NUM, rest):
            return None

    if verb in STRING_VERBS:
        quoted = len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]
        if not quoted and m.group(1)[0].isupper():
            return None  # prose
        text = _unquote(rest)
        if verb == "type" and not text:
            return bad("type needs text")
        if verb == "open" and not text:
            return bad('open needs an app name: open "Safari"')
        return Command(verb, {"text": text}, raw, index)

    if verb == "wait":
        v = _nums([rest], 1) if re.match(_NUM, rest) else None
        if v is None:
            return bad("wait needs MS")
        return Command("wait", {"ms": v[0]}, raw, index)

    if verb == "wait_until":
        text = _label(rest)
        if text is None:
            return bad('wait_until needs quoted text: wait_until "Ready"')
        return Command("wait_until", {"text": text}, raw, index)

    if verb == "open":
        text = _label(rest)
        if not text:
            return bad('open needs an app name: open "Safari"')
        return Command("open", {"text": text}, raw, index)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]

    if verb in {"click", "double", "right_click", "move"}:
        xy = _nums(tokens, 2)
        if xy is None:
            return bad(f"{verb} needs X Y")
        button = "left"
        if verb == "right_click":
            button = "right"
        clicks = 1
        if verb == "double":
            clicks = 2
        args = {"x": xy[0], "y": xy[1], "button": button, "clicks": clicks}
        return Command(verb, args, raw, index)

    if verb == "drag":
        v = _nums(tokens, 4)
        if v is None:
            return bad("drag needs X1 Y1 X2 Y2")
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb == "scroll":
        v = _nums(tokens, 4)
        if v is None:
            return bad("scroll needs X Y DX DY")
        return Command("scroll", {"x": v[0], "y": v[1], "dx": v[2], "dy": v[3]}, raw, index)

    if verb == "press":
        if not tokens:
            return bad("press needs KEY")
        return Command("press", {"key": tokens[0].lower()}, raw, index)

    if verb == "hotkey":
        keys = [k.lower() for k in rest.replace(" ", "").split("+")]
        if len(keys) < 2:
            return bad("hotkey needs at least two keys: hotkey cmd+c")
        return Command("hotkey", {"keys": tuple(keys)}, raw, index)

    if verb == "find_element":
        text = _label(rest)
        if text is None:
            return bad('find_element needs quoted label: find_element "Send"')
        return Command("find_element", {"label": text}, raw, index)

    if verb == "click_element":
        text = _label(rest)
        if text is None:
            return bad('click_element needs quoted element id: click_element "#3"')
        return Command("click_element", {"element_id": text}, raw, index)

    if verb == "click_text":
        text = _label(rest)
        if not text:
            return bad('click_text needs quoted text: click_text "Submit"')
        return Command("click_text", {"text": text}, raw, index)

    if verb == "open":
        text = _label(rest)
        if not text:
            return bad('open needs an app name: open "Safari"')
        return Command("open", {"text": text}, raw, index)

    if verb == "list_apps":
        return Command("list_apps", {}, raw, index)

    if verb == "list_windows":
        return Command("list_windows", {}, raw, index)

    if verb == "focus_window":
        text = _label(rest)
        if not text:
            return bad('focus_window needs a pid or name: focus_window "1234"')
        return Command("focus_window", {"target": text}, raw, index)

    return None


def parse_all(text: str) -> list[Parsed]:
    """Parse all complete command lines from a block of text."""
    out: list[Parsed] = []
    buffer = ""
    index = 0
    for ch in text:
        buffer += ch
        if ch == "\n":
            line, buffer = buffer, ""
            p = parse_line(line, index=index)
            if p is not None:
                out.append(p)
                index += 1
    if buffer.strip():
        p = parse_line(buffer, index=index)
        if p is not None:
            out.append(p)
    return out
