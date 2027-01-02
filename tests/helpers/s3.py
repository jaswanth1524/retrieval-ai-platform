"""An S3-compatible bucket behind a mock transport."""

from __future__ import annotations

from typing import Any

import httpx

from api.s3_source import S3Source
from tests.factories import make_test_settings

S3_SECRET = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"


def listing_page(keys: list[tuple[str, int]], token: str = "") -> bytes:
    contents = "".join(
        f"<Contents><Key>{key}</Key><Size>{size}</Size>"
        "<LastModified>2026-12-01T10:00:00.000Z</LastModified></Contents>"
        for key, size in keys
    )
    more = f"<IsTruncated>true</IsTruncated><NextContinuationToken>{token}</NextContinuationToken>"
    return (
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        + contents
        + (more if token else "<IsTruncated>false</IsTruncated>")
        + "</ListBucketResult>"
    ).encode()


class Bucket:
    """A bucket behind httpx.MockTransport: two listing pages, then the objects."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.params.get("list-type") == "2":
            keys = sorted((key, len(body)) for key, body in self.objects.items())
            if request.url.params.get("continuation-token") == "next":
                return httpx.Response(200, content=listing_page(keys[2:]))
            return httpx.Response(
                200, content=listing_page(keys[:2], token="next" if keys[2:] else "")
            )
        key = request.url.path.split("/", 2)[2]
        if key not in self.objects:
            return httpx.Response(404)
        return httpx.Response(200, content=self.objects[key])


def bucket_source(bucket: Bucket, **settings: Any) -> S3Source:
    config = make_test_settings(
        s3_bucket="docs",
        s3_endpoint="https://minio.example:9000",
        s3_prefix="team/",
        s3_access_key_id="AKID",
        s3_secret_access_key=S3_SECRET,
        **settings,
    )
    return S3Source(config, client=httpx.Client(transport=httpx.MockTransport(bucket)))
