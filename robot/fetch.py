"""Everything that goes over the network: HTTPS only, with retries, and nothing unchecked."""

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

ATTEMPTS = 3
TIMEOUT = 60
# The largest download (MySQL) is about 170 MB.
MAX_BYTES = 1024 * 1024 * 1024


class FetchError(Exception):
    pass


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise FetchError("redirected away from HTTPS: " + newurl)
        follow = super().redirect_request(req, fp, code, msg, headers, newurl)
        # The token belongs to api.github.com and to nobody a redirect may lead to.
        if follow is not None:
            follow.headers.pop("Authorization", None)
        return follow


class Web:
    def __init__(self):
        self.opener = urllib.request.build_opener(HttpsOnly)

    def _open(self, url, method="GET"):
        if not url.startswith("https://"):
            raise FetchError("not an HTTPS address: " + url)
        request = urllib.request.Request(url, method=method, headers={"User-Agent": "catalog-updater/1.0"})
        token = os.environ.get("GITHUB_TOKEN")
        if token and urllib.parse.urlsplit(url).hostname == "api.github.com":
            request.add_header("Authorization", "Bearer " + token)
        return self.opener.open(request, timeout=TIMEOUT)

    def _retry(self, url, attempt):
        """Runs `attempt`; a definite answer (4xx) is final, anything else is tried again."""
        problem = None
        for turn in range(ATTEMPTS):
            if turn:
                time.sleep(5 * turn)
            try:
                return attempt()
            except urllib.error.HTTPError as e:
                problem = "HTTP %d" % e.code
                if e.code < 500 and e.code != 429:
                    break
            # HTTPException: the connection broke in the middle of an answer. It is not an OSError.
            except (OSError, ValueError, http.client.HTTPException) as e:
                problem = str(e)
        raise FetchError("%s: %s" % (url, problem))

    def text(self, url):
        def attempt():
            with self._open(url) as answer:
                return answer.read(32 * 1024 * 1024).decode("utf-8", "replace")
        return self._retry(url, attempt)

    def json(self, url):
        text = self.text(url)
        try:
            return json.loads(text)
        except ValueError as e:
            raise FetchError("%s: not JSON (%s)" % (url, e))

    def exists(self, url):
        """Whether the file is there. Only a 404 means no; a refusal is an error, because taking
        it for "not released yet" would hide every later version."""
        def attempt():
            try:
                with self._open(url, "HEAD"):
                    return True
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return False
                raise
        return self._retry(url, attempt)

    def download(self, url, target):
        """Saves `url` to `target`; answers `{size, sha256, md5}` of what arrived."""
        def attempt():
            sums = {"sha256": hashlib.sha256(), "md5": hashlib.md5()}
            size = 0
            with self._open(url) as answer, open(target, "wb") as out:
                expected = answer.headers.get("Content-Length")
                for block in iter(lambda: answer.read(1024 * 1024), b""):
                    size += len(block)
                    if size > MAX_BYTES:
                        raise FetchError(url + ": larger than any package")
                    for s in sums.values():
                        s.update(block)
                    out.write(block)
            if expected and int(expected) != size:
                raise OSError("got %d of %s bytes" % (size, expected))
            return dict({name: s.hexdigest() for name, s in sums.items()}, size=size)
        return self._retry(url, attempt)


def checksum_for(text, name):
    """The digest a publisher's checksum file gives for `name` (`<hex>  name` or `<hex> *name`)."""
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{32,64})\s+\*?(\S+)", line.strip())
        if match and match.group(2) == name:
            return match.group(1).lower()
    raise FetchError("no checksum for " + name)
