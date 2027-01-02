"""A setting that stops startup: what the error says, and what it must not."""

import pytest
from pydantic import ValidationError

from api.settings import AppSettings


def test_an_error_about_two_settings_doesnt_print_the_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_KEY", "a-key-nobody-should-see")
    monkeypatch.setenv("S3_BUCKET", "docs")
    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    with pytest.raises(ValidationError) as caught:
        AppSettings()
    said = str(caught.value)
    assert "S3_ALLOW_HTTP" in said
    assert "nobody-should-see" not in said


def test_an_error_about_one_setting_still_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_INTERVAL_SECONDS", "often")
    with pytest.raises(ValidationError, match="s3_interval_seconds"):
        AppSettings()
