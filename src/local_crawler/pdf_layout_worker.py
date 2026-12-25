"""The text of PDF pages by position (`pdf_layout`), read in a process of its own: both ends of that talk.

The parent's end imports no native library.
"""

from __future__ import annotations

import atexit
import time

from ._parser_workers import default_permits
from .document_base import DocumentParseError
from .native_process import NativeWorker, Refused, command, serve

MEMORY_LIMIT = 1024 * 1024 * 1024
SILENCE = 30.0             # seconds without a word: PDFium hangs in the page it has begun
MAX_CRASHES = 3            # pages given up in one document before the rest is


def _command() -> list[str]:
    return command("pdf_layout_worker", "--pdf-layout-worker")


# As many at once as there are documents read at once.
worker = NativeWorker(lambda: _command(), processes=default_permits(documents=True), start_seconds=30)
atexit.register(worker.close)


def read_layout(content: bytes, first: int, last: int, *, seconds: float, blocks: bool = False,
                unlocked: bool = False) -> dict[int, dict]:
    """The pages that could be read: number -> `text_state`, `facts`, `markdown` and `blocks`.

    A page that ends or stops the process is given up, and the others are read again without it. A document that PDFium
    refuses has no such pages.
    """
    deadline = time.monotonic() + seconds
    grace = min(5.0, 0.2 * seconds)      # the child keeps to the time itself and still has to say what it got
    pages: dict[int, dict] = {}
    skip: list[int] = []
    while len(skip) < MAX_CRASHES and time.monotonic() < deadline:
        begun = None
        request = {"first": first, "last": last, "seconds": deadline - time.monotonic(), "skip": skip, "blocks": blocks,
                   "unlocked": unlocked}
        try:
            for message in worker.talk(request, content, deadline=deadline + grace, silence=SILENCE):
                if "begin" in message:
                    begun = message["begin"]
                else:
                    begun = None
                    pages[message.pop("number")] = message
            break
        except Refused:
            break
        except (EOFError, TimeoutError):
            if begun is None or begun in skip:
                break
            skip.append(begun)
    return pages


def main(_arguments: list[str] = ()) -> int:
    def prepare():
        import pypdf  # noqa: F401  (loaded before the door is closed)
        from .pdf_layout import iter_pages

        def answer(request: dict, content: bytes, send) -> None:
            deadline = time.monotonic() + request["seconds"]
            try:
                for page in iter_pages(content, request["first"], request["last"], deadline=deadline,
                                       skip=request["skip"], begin=lambda number: send({"begin": number}),
                                       unlocked=request["unlocked"]):
                    send({"number": page.number, "text_state": page.text_state, "facts": page.facts,
                          "markdown": page.markdown, "blocks": [[block.kind, block.box, block.markdown]
                                                                for block in page.blocks] if request["blocks"] or page.text_state == "scan" else []})
            except DocumentParseError as exc:
                raise Refused(exc.code, str(exc)) from None
        return answer

    return serve(prepare, memory=MEMORY_LIMIT)
