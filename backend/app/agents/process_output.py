"""Bound subprocess output while preserving the start of a pytest failure report."""
import asyncio
import re

_TAIL = 128 * 1024
_FAILURE = 12 * 1024
_SECTION = re.compile(rb"^={3,256} (?:ERRORS|FAILURES) ={3,256}", re.MULTILINE)
_DIAGNOSTIC_LIMIT = 4000
_GAP = "\n… 已省略部分日志 …\n"


async def read_output(stream: asyncio.StreamReader) -> str:
    """Drain the entire pipe, keeping bounded excerpts even for one huge line."""
    first = bytearray()
    tail = bytearray()
    total = 0
    start = None
    while chunk := await stream.read(32 * 1024):
        total += len(chunk)
        tail.extend(chunk)
        if start is None:
            # Overlap reads so a split heading cannot lose the first traceback.
            match = _SECTION.search(tail, max(0, len(tail) - len(chunk) - 540))
            if match:
                start = total - len(tail) + match.start()
                first.extend(tail[match.start():match.start() + _FAILURE])
        elif len(first) < _FAILURE:
            first.extend(chunk[:_FAILURE - len(first)])
        if len(tail) > _TAIL:
            del tail[:-_TAIL]

    omitted = total - len(tail)
    if start is not None and start < omitted:
        overlap = max(0, start + len(first) - omitted)
        if overlap:
            tail = first + tail[overlap:]
        else:
            tail = first + _GAP.encode() + tail
    # PostgreSQL JSON cannot persist NUL characters from binary process logs.
    return tail.decode("utf-8", errors="replace").replace("\x00", "\ufffd")


def pytest_excerpt(output: str) -> str:
    """Keep the first error and the final summary inside the existing UI budget."""
    if len(output) <= _DIAGNOSTIC_LIMIT:
        return output
    header = re.search(r"^={3,256} (?:ERRORS|FAILURES) ={3,256}", output, re.MULTILINE)
    prefix = ""
    if header and header.start() < len(output) - _DIAGNOSTIC_LIMIT:
        prefix = output[header.start():header.start() + 1600].rstrip() + _GAP
    remaining = _DIAGNOSTIC_LIMIT - len(prefix)
    tail = output[-remaining:]
    # Don't turn a partial line into a new, apparently relative source path.
    if output[-remaining - 1] != "\n":
        tail = "…" + tail[1:]
    return prefix + tail
