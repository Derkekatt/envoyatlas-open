"""Large pages are made smaller on the way out (28 December 2026).

Nginx does not compress what the application answers: somebody who can make a
browser ask for a page many times, and who sees how large each answer is,
could then guess a secret in it (BREACH). Django's own ``gzip_page`` hides the
exact size with a name of random length in the header, and the CSRF tokens in
the pages are masked for each request. This does the same, only faster: a page
with a map is mostly numbers, and level 4 makes it as small as Django's level
6 in a quarter of the time (1.35 MB became 294 kB in 18 instead of 78 ms).
"""
from functools import wraps
import gzip
import re
import secrets

from django.utils.cache import patch_vary_headers

LEVEL = 4
WORTH_IT = 1000  # bytes
LONGEST_NAME = 100
ACCEPTS = re.compile(r"\bgzip\b")
HAS_NAME = 8  # The flag in the gzip header that says a file name follows.


def pack(body):
    """For an answer that is public or carries nothing secret."""
    return gzip.compress(body, compresslevel=LEVEL, mtime=0)


def pack_page(body):
    """``pack`` with a name of random length in the header, so the size says little."""
    packed = memoryview(pack(body))
    name = b"a" * secrets.randbelow(LONGEST_NAME + 1) + b"\x00"
    return bytes(packed[:3]) + bytes([HAS_NAME]) + bytes(packed[4:10]) + name + bytes(packed[10:])


def compressed_page(view):
    @wraps(view)
    def answer(request, *arguments, **options):
        response = view(request, *arguments, **options)
        if response.streaming or len(response.content) < WORTH_IT or response.has_header("Content-Encoding"):
            return response
        patch_vary_headers(response, ("Accept-Encoding",))
        if ACCEPTS.search(request.headers.get("Accept-Encoding", "")):
            response.content = pack_page(response.content)
            response["Content-Encoding"] = "gzip"
            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))
        return response
    return answer
