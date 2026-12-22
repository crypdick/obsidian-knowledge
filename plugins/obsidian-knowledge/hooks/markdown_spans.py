"""Mask non-semantic Markdown spans without changing source offsets."""

from __future__ import annotations

import re

TOKEN_RE = re.compile(
    r"^(?: {0,3}> ?)* {0,3}(?P<fence>`{3,}(?=[^`\r\n]*\r?$)|~{3,})(?P<info>[^\r\n]*)"
    r"|(?P<indent>^(?: {4}|\t)[^\r\n]*)"
    r"|(?P<comment><!--)|(?P<ticks>`+)",
    re.MULTILINE,
)


def _fence_end(content: str, opening: re.Match[str]) -> int:
    fence = opening["fence"]
    for token in TOKEN_RE.finditer(content, opening.end()):
        marker = token["fence"]
        if marker and marker.startswith(fence) and not token["info"].strip():
            return token.end()
    return len(content)


def _span_end(content: str, token: re.Match[str]) -> int:
    if token["fence"]:
        return _fence_end(content, token)
    if token["indent"]:
        return token.end()

    start = token.start()
    while start > 0 and content[start - 1] == "\\":
        start -= 1
    if (token.start() - start) % 2:
        return token.start()

    if token["comment"]:
        closing = content.find("-->", token.end())
        return len(content) if closing == -1 else closing + 3

    for following in TOKEN_RE.finditer(content, token.end()):
        if following["fence"]:
            break
        if following["ticks"] == token["ticks"]:
            return following.end()
    return token.start()


def markdown_text(content: str) -> str:
    """Mask code, HTML comments, and escaped brackets, retaining line endings.

    The first opener owns its span: markers inside comments or code are
    literal. Unmatched inline delimiters remain text. This is a small lexical
    boundary, not a complete Markdown renderer.
    """
    masked = list(content)
    offset = 0
    while token := TOKEN_RE.search(content, offset):
        end = _span_end(content, token)
        for index in range(token.start(), end):
            if content[index] not in "\r\n":
                masked[index] = " "
        offset = max(end, token.end())

    for match in re.finditer(r"(\\+)\[", "".join(masked)):
        if len(match[1]) % 2:
            masked[match.end() - 1] = " "
    return "".join(masked)
