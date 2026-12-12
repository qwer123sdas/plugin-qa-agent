"""Observe a response's top-level section labels independently of a Judge."""

import re


HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$")
BOLD = re.compile(r"^ {0,3}\*\*(.+?)\*\*:?\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
NUMBER = re.compile(r"^[0-9]+[.)][ \t]+")


def section_labels(raw, expected):
    """Observe labels and byte ranges with Markdown decoration removed."""
    observed = []
    offset = 0
    fence = None
    for line in raw.splitlines(keepends=True):
        text = line.decode("utf-8").rstrip("\r\n")
        if marker := FENCE.match(text):
            run, remainder = marker.groups()
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not remainder.strip():
                fence = None
        elif fence is None:
            match = HEADING.match(text)
            bold = BOLD.match(text)
            if match or bold:
                title = (match or bold)[1].strip()
                if match:
                    title = re.sub(r"[ \t]+#+$", "", title).strip()
                title = NUMBER.sub("", title).removesuffix(":").strip()
                if match or title in expected:
                    observed.append((title, (offset, offset + len(text.encode("utf-8")))))
        offset += len(line)
    return observed
