"""Page ranges such as "1-3,5,8-": 1-based text in, 0-based page indexes out."""

import re

from pdf import doc
from plugkit.cancel import Failure

_PART = re.compile(r"(\d{1,7})(?:(-)(\d{0,7}))?")
_LONG = re.compile(r"\d{8}")


def parse_ranges(text, count, limit=None):
    """The 0-based pages named by a comma list of N, A-B (A may be above B: reversed) and A- (to the last page).
    Repeats are kept, but the list never grows past `limit` pages (DOCK_PDF_MAX_PAGES): it fails as soon as the
    running total would. Raises Failure naming the part that is wrong."""
    limit = doc.max_pages() if limit is None else limit
    pages: list[int] = []
    for raw in text.split(","):
        part = raw.strip()
        shown = doc.clean(part, 40)
        if _LONG.search(part):
            raise Failure(f"pdf: a number in '{shown}' is too long; page numbers have at most 7 digits")
        match = _PART.fullmatch(part)
        if not match:
            raise Failure(f"pdf: bad page range '{shown}'; use N, A-B or A- separated by commas")
        first = int(match.group(1))
        last = first if match.group(2) is None else (int(match.group(3)) if match.group(3) else count)
        for n in (first, last):
            if n < 1 or n > count:
                raise Failure(f"pdf: page {n} in '{shown}' is outside 1-{count}")
        if len(pages) + abs(last - first) + 1 > limit:
            raise Failure(f"pdf: the range selects more than {limit} pages (at '{shown}'), "
                          f"over the limit DOCK_PDF_MAX_PAGES={limit}")
        pages += range(first - 1, last) if first <= last else range(first - 1, last - 2, -1)
    return pages
