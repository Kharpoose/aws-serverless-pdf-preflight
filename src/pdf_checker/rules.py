"""Preflight rules: decide whether a PDF is accepted.

There is no AWS code in this file on purpose. The rules only look at the
dictionary that read_pdf_info() returns, so they can be tried out on a laptop
without a bucket or a queue.

To add a rule, write a function that takes `info` and returns a violation (or
None when the PDF is fine), and add it to RULES at the bottom.
"""

# Finished sizes in millimetres: (short side, long side).
# B5 is the JIS size used in Japan (182 x 257), not ISO B5 (176 x 250).
ALLOWED_SIZES = {
    "A3": (297, 420),
    "A4": (210, 297),
    "A5": (148, 210),
    "B5": (182, 257),
}
TOLERANCE_MM = 1.0

# A 500-page file can break the same rule 500 times. Naming the first few pages
# is enough to find the problem, and it keeps the stored result small.
MAX_PAGES_LISTED = 10


def violation(rule, message, pages=()):
    result = {"rule": rule, "message": message}
    if pages:
        result["pages"] = list(pages)[:MAX_PAGES_LISTED]
    return result


def sides(page):
    """Return (short side, long side), so portrait and landscape compare equal."""
    return tuple(sorted((page["widthMm"], page["heightMm"])))


def same_size(a, b):
    return all(abs(x - y) <= TOLERANCE_MM for x, y in zip(a, b))


def size_name(page):
    """Return "A4", "B5", ... or None when the page has no allowed size."""
    for name, size in ALLOWED_SIZES.items():
        if same_size(sides(page), size):
            return name
    return None


def check_allowed_size(info):
    bad = [page["page"] for page in info["pages"] if size_name(page) is None]
    if bad:
        allowed = ", ".join(ALLOWED_SIZES)
        return violation(
            "PAGE_SIZE_NOT_ALLOWED", f"{len(bad)} page(s) are not one of: {allowed}", bad
        )
    return None


def check_consistent_size(info):
    first = sides(info["pages"][0])
    different = [page["page"] for page in info["pages"] if not same_size(sides(page), first)]
    if different:
        return violation(
            "MIXED_PAGE_SIZES", f"{len(different)} page(s) differ in size from page 1", different
        )
    return None


RULES = [
    check_allowed_size,
    check_consistent_size,
]


def check(info):
    """Return every violation found; an empty list means the PDF is accepted."""
    # These three stop the check, because without pages there is nothing to measure.
    if not info["readable"]:
        return [violation("UNREADABLE", "The file is damaged or is not a PDF")]
    if info["encrypted"]:
        return [violation("ENCRYPTED", "The PDF is password-protected or has restrictions")]
    if info["pageCount"] == 0:
        return [violation("NO_PAGES", "The PDF has no pages")]

    # The other rules all run, so the user sees every problem at once instead of
    # fixing one, uploading again and finding the next.
    results = [rule(info) for rule in RULES]
    return [result for result in results if result]
