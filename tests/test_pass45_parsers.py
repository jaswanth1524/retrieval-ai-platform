"""Pass 45, second review: what the parsers and the sitemap reader got wrong."""

from __future__ import annotations

from api.sitemap import read_sitemap
from api.url_fetch import FetchedDocument, UrlFetchError

# ---- RTF ---------------------------------------------------------------------------------


# ---- PowerPoint, Word, Writer ------------------------------------------------------------


# ---- Mail, EPUB --------------------------------------------------------------------------


# ---- JSON Lines, XML, sitemaps -----------------------------------------------------------


def test_one_malformed_url_does_not_fail_a_sitemap() -> None:
    def listing(kind: str, entry: str, *urls: str) -> bytes:
        entries = "".join(f"<{entry}><loc>{url}</loc></{entry}>" for url in urls)
        return f"<{kind}>{entries}</{kind}>".encode()

    site = "http://e.com"
    served = {
        f"{site}/index.xml": listing("sitemapindex", "sitemap", "http://[bad", f"{site}/s.xml"),
        f"{site}/s.xml": listing("urlset", "url", "http://[bad", f"{site}/ok"),
    }

    def fetch(url: str) -> FetchedDocument:
        if url not in served:  # as the real fetch refuses it
            raise UrlFetchError("The URL is not valid.")
        return FetchedDocument(filename="s.xml", content=served[url], final_url=url)

    for same_host in (True, False):
        found = read_sitemap(f"{site}/index.xml", fetch, same_host=same_host, limit=10)
        assert found.urls == [f"{site}/ok"]
        assert found.left_out == 1
