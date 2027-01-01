"""Subtitles and transcripts."""

from __future__ import annotations

import pytest

from api.documents import DocumentSection, parse_document_bytes
from tests.factories import make_test_settings


def test_subtitles_group_cues_by_minute_and_drop_timings_and_tags() -> None:
    from api.parsers.common import EmptyDocumentError
    from api.parsers.subtitles import parse_subtitles_document

    sections = parse_subtitles_document(
        "t.srt",
        "1\r\n01:02:03,000 --> 01:02:05,000\r\n<b>Late</b> {\\an8}remark\r\n\r\n"
        "2\r\n00:00:10,000 --> 00:00:12,000\r\nFirst line\r\nsecond line\r\n",
    )
    assert [(s.page, s.section, s.text) for s in sections] == [
        (1, "0:00", "First line second line"),
        (63, "1:02:00", "Late remark"),
    ]
    with pytest.raises(EmptyDocumentError):
        parse_subtitles_document("t.vtt", "WEBVTT\n\nNOTE nothing else\n")


def test_caption_lines_starting_with_note_or_style_are_speech() -> None:
    from api.parsers.subtitles import parse_subtitles_document

    captions = (
        "WEBVTT\n\nNOTE this block is a comment\nstill the comment\n\n"
        "00:00:01.000 --> 00:00:04.000\nNOTE THAT THE DEADLINE IS FRIDAY\n\n"
        "00:00:05.000 --> 00:00:08.000\nSTYLE IS EVERYTHING\nREGION ONE REPORTS\n"
    )
    (section,) = parse_subtitles_document("talk.vtt", captions)
    assert section.text == (
        "NOTE THAT THE DEADLINE IS FRIDAY STYLE IS EVERYTHING REGION ONE REPORTS"
    )
    assert "comment" not in section.text


def test_rolling_captions_are_indexed_once() -> None:
    # The layout automatic captions come in: each cue repeats the line before, and the
    # new line carries a time per word.
    vtt = """WEBVTT
Kind: captions

00:00:00.000 --> 00:00:02.000 align:start position:0%
hello<00:00:00.500><c> everyone</c><00:00:01.000><c> and</c>

00:00:02.000 --> 00:00:02.010 align:start position:0%
hello everyone and

00:00:02.010 --> 00:00:04.000 align:start position:0%
hello everyone and
welcome<00:00:02.500><c> to</c><00:00:03.000><c> the</c><00:00:03.200><c> course</c>

00:00:04.000 --> 00:00:04.010 align:start position:0%
welcome to the course

00:00:04.010 --> 00:00:06.000 align:start position:0%
welcome to the course
today<00:00:04.500><c> we</c><00:00:05.000><c> start</c>
"""
    (section,) = parse_document_bytes("talk.vtt", vtt.encode())
    assert section.text == "hello everyone and welcome to the course today we start"


def test_a_line_said_twice_is_kept_in_ordinary_subtitles() -> None:
    srt = "1\n00:00:01,000 --> 00:00:02,000\nNo.\n\n2\n00:00:02,000 --> 00:00:03,000\n<i>No.</i>\n"
    (section,) = parse_document_bytes("film.srt", srt.encode())
    assert section.text == "No. No."


def _parse(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def test_a_transcript_names_its_speakers() -> None:
    vtt = """WEBVTT

00:00:01.000 --> 00:00:03.000
<v Ana Ruiz>Good morning.</v>

00:00:03.000 --> 00:00:05.000
<v Ana Ruiz>R&amp;D first.</v>

00:00:05.000 --> 00:00:07.000
<v.loud Ben>Yes.</v> <v Ana Ruiz>Go.</v>

00:01:01.000 --> 00:01:03.000
<v Ana Ruiz>Next <i>item</i>.</v>
"""
    assert [section.text for section in _parse("m.vtt", vtt)] == [
        "Ana Ruiz: Good morning. R&D first. Ben: Yes. Ana Ruiz: Go.",
        "Ana Ruiz: Next item.",
    ]
