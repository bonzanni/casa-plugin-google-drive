import io
import os
import zipfile

import pytest

import chat_kinds
from chat_kinds import KINDS, TooLarge, as_zip, choose

MB = 1024 * 1024

PDF = b"%PDF-1.7\n" + b"x" * 100
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100
CSV = b"a,b\n1,2\n"


def _docx() -> bytes:
    """Made at collection: with a fixed time its bytes, and so the test names, are the same in every process."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in (("[Content_Types].xml", "<Types/>"), ("word/document.xml", "<doc/>")):
            z.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), text)
    return buf.getvalue()


@pytest.mark.parametrize("name,data,kind", [
    ("report.pdf", PDF, "document"),
    ("photo.JPG", JPEG, "photo"),
    ("table.csv", CSV, "text"),
    ("letter.docx", _docx(), "office"),
])
def test_a_kind_casa_accepts_goes_as_it_is(name, data, kind):
    d = choose(name, data)
    assert (d.kind, d.filename, d.data, d.zipped) == (kind, name, data, False)


def test_a_kind_casa_lacks_is_zipped_with_the_reason():
    data = b"ftypheic" + b"x" * 50
    d = choose("pic.heic", data)
    assert d.zipped and d.kind == "zip" and d.filename == "pic.heic.zip"
    assert d.reason == "Casa's chat has no kind for .heic files, so it is inside a zip."
    with zipfile.ZipFile(io.BytesIO(d.data)) as z:
        assert z.namelist() == ["pic.heic"]
        assert z.read("pic.heic") == data
    assert KINDS["zip"].accepts(d.data)


def test_a_file_over_its_kinds_cap_is_zipped_with_the_reason():
    data = b"%PDF-" + b"\0" * (21 * MB)
    d = choose("big.pdf", data)
    assert d.zipped and d.filename == "big.pdf.zip"
    assert d.reason == "The file is over the 20 MB limit for its kind, so it is inside a zip."


def test_the_zip_limit_is_on_the_zip():
    # incompressible data: the zip stays over the zip kind's cap
    with pytest.raises(TooLarge):
        choose("big.heic", os.urandom(21 * MB))
    # compressible data far over the cap raw still fits once zipped
    d = choose("big.heic", b"\0" * (30 * MB))
    assert d.zipped and len(d.data) <= 20 * MB


def test_as_zip_wraps_a_delivery_casa_refused():
    d = as_zip(choose("a.pdf", PDF))
    assert d.zipped and d.kind == "zip" and d.filename == "a.pdf.zip"
    with zipfile.ZipFile(io.BytesIO(d.data)) as z:
        assert z.read("a.pdf") == PDF


def test_the_table_is_casas():
    # Literal copy of Casa v0.397.1 MEDIA_POLICIES (extensions, caps).
    expected = {
        "document": ({".pdf"}, 20 * MB),
        "photo": ({".jpg", ".jpeg", ".png"}, 10 * MB),
        "audio": ({".mp3"}, 20 * MB),
        "voice": ({".ogg", ".oga"}, 20 * MB),
        "zip": ({".zip"}, 20 * MB),
        "text": ({".txt", ".md", ".csv", ".log", ".json", ".yaml", ".yml",
                  ".sta", ".940"}, 5 * MB),
        "office": ({".docx", ".xlsx", ".pptx"}, 20 * MB),
    }
    assert list(KINDS) == list(expected)
    for name, (exts, cap) in expected.items():
        assert KINDS[name].extensions == frozenset(exts)
        assert KINDS[name].size_cap == cap


@pytest.mark.parametrize("name,data", [
    ("x.pdf", b"hello"),
    ("x.txt", b""),
    ("x.docx", b"PK\x03\x04" + b"\0" * 40),
])
def test_content_a_kind_rejects_is_zipped_with_that_reason(name, data):
    d = choose(name, data)
    suffix = "." + name.split(".")[1]
    assert d.zipped and d.filename == name + ".zip"
    assert d.reason == (f"Casa's chat does not accept this file's content as a "
                        f"{suffix} file, so it is inside a zip.")


def test_a_name_without_extension_is_zipped_with_that_reason():
    d = choose("README", b"hello")
    assert d.zipped and d.filename == "README.zip"
    assert d.reason == ("Casa's chat has no kind for a file without an extension, "
                        "so it is inside a zip.")


def test_the_predicates_are_casas():
    # Answers of Casa v0.397.1's predicates on sample bytes.
    mp3_frame = b"\xff\xfb\x90\x00" + b"\0" * 10
    adts = b"\xff\xf1\x50\x80" + b"\0" * 10
    zip_local = b"PK\x03\x04" + b"\0" * 30
    cases = {
        "document": [(b"%PDF-1.4", True), (b"hello", False), (b"", False)],
        "photo": [(b"\xff\xd8\xff\xe0", True), (b"\x89PNG\r\n\x1a\n", True),
                  (b"GIF89a", False)],
        "audio": [(b"ID3\x04", True), (mp3_frame, True), (adts, False),
                  (b"\xff", False)],
        "voice": [(b"OggS" + b"\0" * 20 + b"OpusHead", True),
                  (b"OggS" + b"\0" * 80 + b"OpusHead", False), (b"OggS", False)],
        "zip": [(zip_local, True), (b"PK\x03\x04", False),
                (b"PK\x05\x06" + b"\0" * 18, True), (b"PK\x05\x06", False),
                (b"MZ" + zip_local, False)],
        "text": [(b"a,b\n1,2\n", True), (b"", False), (b"\xff\xfe", False),
                 (b"a\x1b[0m", False), (b"tab\tok\r\n", True)],
        "office": [(zip_local + b"[Content_Types].xml", True), (zip_local, False),
                   (b"[Content_Types].xml", False)],
    }
    assert set(cases) == set(KINDS)
    for name, samples in cases.items():
        for data, want in samples:
            assert KINDS[name].accepts(data) is want, (name, data)
