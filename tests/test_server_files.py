"""Reading a file's content, downloading it to the handoff folder, and the reads Google asks about.

Google's server is `FakeGoogleMcp` (or `Versions`, a file that changes) behind the real sign-in
(`served`); the CLI is the stand-in build of tests/cli_standin.py (`Rig`). What is checked is what
leaves for Google, what the stand-in was started with, what is in the handoff folder and the text
the agent gets.
"""
import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest
from casa_google_signin import ConfirmationRequired

import casa_handoff
import cli_run
import file_bytes
import server
from cli_builds import NO_PLATFORM, NO_START
from content import WHOLE_TEXT_LIMIT, NoToken
from drive_shape import METADATA_ARGS
from file_bytes import FALLBACK_NOTE, TOOL_CALL_TEXT_DOWNLOAD_LIMIT, TOOL_CALL_UPLOAD_LIMIT, DownloadFailed
from helpers import run
from test_file_bytes import ALLOW_ONCE, CLI_DOWNLOADED, ERR, NOT_FOUND, OUT, Rig, flags, serves

HERE = Path(__file__).parent
MAX = casa_handoff.MAX_FILE_BYTES


def recorded(name: str):
    return json.loads((HERE / "fixtures" / name).read_text())


TEXT = recorded("get_file_metadata_text.json")          # Notes.md, text/markdown, 43 bytes
PDF = recorded("get_file_metadata_pdf.json")
DOC = recorded("get_file_metadata_google_doc.json")
SHEET = recorded("get_file_metadata_google_sheet.json")
NOTES = base64.b64decode(recorded("download_file_content_text.json")["content"])
RENDERED_TEXT = recorded("read_file_content_text.json")
RENDERED_PDF = recorded("read_file_content_pdf.json")
RENDERED_SHEET = recorded("read_file_content_google_sheet.json")
RENDERED_DOC = {"fileContent": "Meeting notes\n\nAn example document.", "title": DOC["title"], "viewUrl": DOC["viewUrl"]}
OLD = (HERE / "fixtures" / "rev_old.md").read_bytes()
CURRENT = (HERE / "fixtures" / "rev_current.md").read_bytes()
REVISION = "0B1vT8JIbGFfSEmVaNJYCCMzRKystPJk4INgXaTL0K9koj2QXLI"
PDF_TYPE = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SLIDES = "application/vnd.google-apps.presentation"
MD, DL, RFC = "get_file_metadata", "download_file_content", "read_file_content"
assert len(NOTES) == int(TEXT["fileSize"]) == 43 and len(OLD) == len(CURRENT) == 35 and OLD != CURRENT


def details(base: dict = TEXT, **changed) -> dict:
    """A file's details as Google gives them, with `changed` fields; a field changed to None is left out."""
    got = {**copy.deepcopy(base), **changed}
    return {key: value for key, value in got.items() if value is not None}


def bytes_of(data: bytes) -> dict:
    """Google's answer to download_file_content."""
    return {"content": base64.b64encode(data).decode("ascii"), "id": TEXT["id"], "mimeType": TEXT["mimeType"],
            "title": TEXT["title"]}


def details_call(meta: dict, confirm: str = "none") -> tuple:
    return (MD, {"fileId": meta["id"], **METADATA_ARGS}, confirm)


def bytes_call(meta: dict, confirm: str = "none", **more) -> tuple:
    return (DL, {"fileId": meta["id"], **more}, confirm)


def rendering_call(meta: dict, confirm: str = "none", **more) -> tuple:
    return (RFC, {"fileId": meta["id"], **more}, confirm)


def served_text(tool: str, **arguments) -> str:
    return run(getattr(server, tool), **arguments)


def result_of(tool: str, **arguments) -> dict:
    return json.loads(served_text(tool, **arguments))


def refusal(tool: str, **arguments) -> str:
    with pytest.raises(ValueError) as refused:
        served_text(tool, **arguments)
    return str(refused.value)


def asks(tool: str, arguments: dict) -> ConfirmationRequired:
    return ConfirmationRequired(tool, arguments, ["ALLOW_ONCE", "DENY"], "Google asks first.")


@pytest.fixture(autouse=True)
def handoff(tmp_path, monkeypatch) -> Path:
    """Casa's handoff folder."""
    root = tmp_path / "handoff"
    root.mkdir()
    monkeypatch.setenv(casa_handoff.HANDOFF_ENV, str(root))
    return root


def published(handoff: Path) -> list[Path]:
    """Every file in the handoff folder, staging included."""
    return sorted(path for path in handoff.rglob("*") if path.is_file())


@pytest.fixture
def rig_of(tmp_path, fake, leak_guard, monkeypatch):
    """A data folder with a build of the stand-in program, as the server's own builds and run
    folders. Made before the first tool call, which builds the file route over them."""
    made = []

    def make(**kwargs) -> Rig:
        rig = Rig(tmp_path / f"rig-{len(made)}", fake, leak_guard, **kwargs)
        monkeypatch.setattr(server, "_builds", rig.builds)
        monkeypatch.setattr(server, "_run_dirs", rig.run_dirs)
        made.append(rig)
        return rig
    return make


def cli(rig_of) -> Rig:
    """A build this process has seen start: the CLI carries every download."""
    rig = rig_of()
    rig.known()
    return rig


def no_start(rig_of) -> Rig:
    """A build whose `version` fails: the tool call carries every download, with NO_START."""
    rig = rig_of()
    rig.plan(version=[["write", ERR, "cannot run here\n"], ["exit", 1]])
    return rig


ROUTES = ["tool call", "cli"]
routes = pytest.mark.parametrize("route", ROUTES)


def on(route: str, rig_of) -> Rig | None:
    return cli(rig_of) if route == "cli" else None


def gave(route: str, rig: Rig | None, fake, data: bytes) -> None:
    """The route serves `data` as the file's bytes."""
    if route == "cli":
        rig.plan(*serves(data))
    else:
        fake.answers[DL] = bytes_of(data)


FALLBACK = FALLBACK_NOTE.format(reason=NO_PLATFORM)        # `served` has no build for any platform


def test_the_fixed_sentences():
    assert server.PDF_LIMIT == ("Google returns at most the first 80 pages of a PDF and does not say when it stopped,"
                                " so this may not be the whole document. download_file gets the whole file.")
    assert server.SHEET_SAMPLE == "This is a description of the spreadsheet with a sample of its data, not all of it."
    assert server.TEXT_TOO_LARGE == ("This text file is {size} bytes, more than a tool call can download (Google's"
                                     " limit is about 10 MB).")
    assert server.BY_DOWNLOAD == " download_file gets it whole."
    assert server.BY_LINK == " Its link: {link}"
    assert server.TOO_BIG == "This file is {size} bytes and Casa hands over at most 25,000,000. Its link: {link}"
    assert server.UNCHECKED == ("Drive reports no size for an export or an older version, so whether this file is"
                                " complete was not checked.")
    assert server.SHORT_TEXT == ("Drive reports {expected} bytes for this file and {received} arrived, so nothing"
                                 " was saved. Try again.")
    assert server.PRODUCER == "google-drive"
    assert server.DOWNLOAD_QUIET == ("Google's file-transfer program stopped without saying why, so nothing was"
                                     " downloaded. Try again.")
    assert server.NO_SIZE == ("Drive reports no size for this file, so whether it arrived whole cannot be checked and"
                              " nothing was saved. Its link: {link}")
    assert NoToken.NO_ETAG.value == ("Google gave no version token for this file, so this read is not a basis for"
                                     " replacing it.")


# ── A text file's own text ─────────────────────────────────────────────────────────────────────

def test_a_text_file_comes_back_exact_with_its_token_last(served, fake):
    fake.answers[MD] = details()
    fake.answers[DL] = bytes_of(NOTES)
    text = served_text("read_file_content", fileId=TEXT["id"])
    assert json.loads(text) == {"content_origin": server.THIRD_PARTY, "title": TEXT["title"], "link": TEXT["viewUrl"],
                                "text": NOTES.decode(), "etag": TEXT["etag"]}
    assert list(json.loads(text)) == ["content_origin", "title", "link", "text", "etag"]
    assert text.endswith(json.dumps({"etag": TEXT["etag"]})[1:])
    assert fake.calls == [details_call(TEXT), bytes_call(TEXT)]

    # A byte-order mark, every kind of line ending and no final newline: the text is the bytes.
    odd = "﻿one\r\ntwo\rthree\néfour".encode()
    fake.calls.clear()
    fake.answers[MD] = details(fileSize=str(len(odd)))
    fake.answers[DL] = bytes_of(odd)
    got = result_of("read_file_content", fileId=TEXT["id"])
    assert got["text"].encode("utf-8") == odd and got["etag"] == TEXT["etag"]


@pytest.mark.parametrize("kind", ["application/json", "text/plain", "text/csv"])
def test_every_text_type_is_read_from_its_bytes(served, fake, kind):
    fake.answers[MD] = details(mimeType=kind)
    fake.answers[DL] = bytes_of(NOTES)
    assert result_of("read_file_content", fileId=TEXT["id"])["etag"] == TEXT["etag"]
    assert [call[0] for call in fake.calls] == [MD, DL]


def test_an_empty_file_is_whole(served, fake, handoff):
    """Review Focus 5: 0 bytes, reported as 0, is a whole read and a whole download."""
    fake.answers[MD] = [details(fileSize="0"), details(fileSize="0")]
    fake.answers[DL] = [bytes_of(b""), bytes_of(b"")]
    got = result_of("read_file_content", fileId=TEXT["id"])
    assert got["text"] == "" and got["etag"] == TEXT["etag"] and list(got)[-1] == "etag"

    got = result_of("download_file", fileId=TEXT["id"])
    assert got["size"] == 0 and got["sha256"] == hashlib.sha256(b"").hexdigest() and got["etag"] == TEXT["etag"]
    assert [path.read_bytes() for path in published(handoff)] == [b""]


# ── Guard 2: a token only for a whole read, the one read before the bytes ──────────────────────

VERSIONS = [(OLD, "ETAG-OF-VERSION-A"), (CURRENT, "ETAG-OF-VERSION-B")]


class Versions:
    """Google's server holding one text file at version A, which becomes version B, of the same
    size, the moment a read of its bytes ends."""

    def __init__(self):
        self.now = 0
        self.calls: list[tuple[str, dict, str]] = []

    async def call(self, tool, arguments, *, confirm="none"):
        self.calls.append((tool, copy.deepcopy(arguments), confirm))
        data, etag = VERSIONS[self.now]
        if tool == MD:
            return details(fileSize=str(len(data)), etag=etag)
        assert tool == DL
        answer = bytes_of(data)
        self.now = 1
        return answer


@pytest.mark.parametrize("how", ["read_file_content", "download_file by tool call", "download_file by the CLI"])
def test_the_token_is_the_one_read_before_the_bytes(served, rig_of, monkeypatch, handoff, how):
    """With B's token beside A's bytes, an edit made from A would overwrite B."""
    drive = Versions()
    monkeypatch.setattr(server._signin, "google_mcp", lambda **_: drive)
    tool = how.split()[0]
    if how.endswith("CLI"):
        rig = cli(rig_of)
        rig.plan(*serves(OLD))
        real = cli_run.run

        async def then_b(*args, **kwargs):
            ran = await real(*args, **kwargs)
            drive.now = 1
            return ran
        monkeypatch.setattr(cli_run, "run", then_b)
    text = served_text(tool, fileId=TEXT["id"])
    got = json.loads(text)
    assert got["etag"] == "ETAG-OF-VERSION-A" and "ETAG-OF-VERSION-B" not in text and drive.now == 1
    if tool == "read_file_content":
        assert got["text"].encode() == OLD
    else:
        assert Path(got["handoff_path"]).read_bytes() == OLD and published(handoff) == [Path(got["handoff_path"])]
    if how.endswith("CLI"):
        assert drive.calls == [details_call(TEXT)] and len(rig.transfers()) == 1
    else:
        assert drive.calls == [details_call(TEXT), bytes_call(TEXT)]


LONG = b"a" * WHOLE_TEXT_LIMIT

# name: (tool, arguments, Google's answers, the reason)
NO_TOKEN = {
    "short bytes": ("read_file_content", {}, {MD: details(fileSize="44"), DL: bytes_of(NOTES)}, NoToken.SHORT),
    "longer bytes": ("read_file_content", {}, {MD: details(fileSize="42"), DL: bytes_of(NOTES)}, NoToken.SHORT),
    "size unreported": ("read_file_content", {}, {MD: details(fileSize=None), DL: bytes_of(NOTES)},
                        NoToken.SIZE_UNKNOWN),
    "not UTF-8": ("read_file_content", {}, {MD: details(fileSize="3"), DL: bytes_of(b"\xff\xfe\x00"),
                                            RFC: RENDERED_TEXT}, NoToken.NOT_UTF8),
    "a PDF": ("read_file_content", {}, {MD: PDF, RFC: RENDERED_PDF}, NoToken.RENDERING),
    "a Google Doc": ("read_file_content", {}, {MD: DOC, RFC: RENDERED_DOC}, NoToken.RENDERING),
    "comments on a text file": ("read_file_content", {"includeComments": True}, {MD: TEXT, RFC: RENDERED_TEXT},
                                NoToken.RENDERING),
    "a truncated text": ("read_file_content", {}, {MD: details(fileSize=str(len(LONG))), DL: bytes_of(LONG)},
                         NoToken.PARTIAL),
    "an export": ("download_file", {}, {MD: DOC, DL: bytes_of(b"%PDF-1.4 an export")}, NoToken.EXPORT),
    "an export of a file that is not Google's": ("download_file", {"exportMimeType": PDF_TYPE},
                                                 {MD: TEXT, DL: bytes_of(NOTES)}, NoToken.EXPORT),
    "a whole read without an etag": ("read_file_content", {}, {MD: details(etag=None), DL: bytes_of(NOTES)},
                                     NoToken.NO_ETAG),
    "a whole download without an etag": ("download_file", {}, {MD: details(etag=None), DL: bytes_of(NOTES)},
                                         NoToken.NO_ETAG),
    "over the upload limit without a build": (
        "download_file", {}, {MD: details(fileSize=str(TOOL_CALL_UPLOAD_LIMIT + 1)),
                              DL: bytes_of(b"a" * (TOOL_CALL_UPLOAD_LIMIT + 1))}, NoToken.TOO_LARGE),
    "an older revision": ("download_file", {"revisionId": REVISION}, {MD: TEXT}, NoToken.OLD_REVISION),
    # A Google file of a kind without an export list: what arrives is still Google's export of it.
    "a Google file of another kind": ("download_file", {}, {MD: details(DOC, mimeType=SLIDES, fileSize="999"),
                                                            DL: bytes_of(b"an export of the slides")}, NoToken.EXPORT),
}


@pytest.mark.parametrize("case", list(NO_TOKEN))
def test_no_token_for_each_other_case(served, fake, rig_of, case):
    tool, arguments, answers, reason = NO_TOKEN[case]
    if "revisionId" in arguments:
        cli(rig_of).plan(["on", f"--revisionId={REVISION}", serves(OLD), serves(CURRENT)])
    fake.answers.update(copy.deepcopy(answers))
    text = served_text(tool, fileId=answers[MD]["id"], **arguments)
    got = json.loads(text)
    assert got["replaceable"] == reason.value and list(got)[-1] == "replaceable" and "etag" not in got
    if "etag" in answers[MD]:
        assert answers[MD]["etag"] not in text


def test_a_text_of_the_whole_limit_less_one_byte_of_room_comes_whole(served, fake):
    """The nearest a long text comes to being cut: as long as fits with its token, it is whole."""
    fake.answers[MD] = details()
    fake.answers[DL] = bytes_of(NOTES)
    room = WHOLE_TEXT_LIMIT - len(served_text("read_file_content", fileId=TEXT["id"]).encode())
    fits = NOTES + b"a" * room
    fake.answers[MD] = details(fileSize=str(len(fits)))
    fake.answers[DL] = bytes_of(fits)
    text = served_text("read_file_content", fileId=TEXT["id"])
    assert len(text.encode()) == WHOLE_TEXT_LIMIT and json.loads(text)["etag"] == TEXT["etag"]


# ── Google's rendering ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("meta, rendered, note", [(PDF, RENDERED_PDF, "PDF_LIMIT"), (SHEET, RENDERED_SHEET, "SHEET_SAMPLE"),
                                                  (DOC, RENDERED_DOC, None)], ids=["PDF", "Sheet", "Doc"])
def test_googles_rendering_says_what_it_is(served, fake, meta, rendered, note):
    fake.answers[MD] = meta
    fake.answers[RFC] = copy.deepcopy(rendered)
    got = result_of("read_file_content", fileId=meta["id"])
    assert got == {"content_origin": server.THIRD_PARTY, **rendered,
                   **({"note": getattr(server, note)} if note else {}), "replaceable": NoToken.RENDERING.value}
    assert list(got)[0] == "content_origin" and list(got)[-1] == "replaceable"
    assert fake.calls == [details_call(meta), rendering_call(meta)]


RENDERING_TOKENS = ("TOKEN-AT-THE-TOP-OF-THE-RENDERING", "TOKEN-INSIDE-THE-RENDERING")


@pytest.mark.parametrize("how", ["a PDF", "comments on a text file", "text that is not UTF-8"])
@pytest.mark.parametrize("shape", ["data", "text only"])
def test_googles_rendering_never_carries_googles_tokens(served, fake, how, shape):
    """Guard 2: a rendering is no basis for replacing the file, so a token Google puts in it never leaves."""
    top, inside = RENDERING_TOKENS
    rendered = {**RENDERED_TEXT, "etag": top, "comments": [{"id": "c1", "fileEtag": inside, "text": "a comment"}]}
    fake.answers[MD] = PDF if how == "a PDF" else details(fileSize="3") if how.startswith("text that") else TEXT
    fake.answers[DL] = bytes_of(b"\xff\xfe\x00")
    fake.answers[RFC] = copy.deepcopy(rendered) if shape == "data" else {"text": json.dumps(rendered)}
    arguments = {"includeComments": True} if how.startswith("comments") else {}
    text = served_text("read_file_content", fileId=fake.answers[MD]["id"], **arguments)
    assert top not in text and inside not in text
    got = json.loads(text)
    assert got["comments"] == [{"id": "c1", "text": "a comment"}] and got["fileContent"] == RENDERED_TEXT["fileContent"]
    assert "etag" not in got and list(got)[-1] == "replaceable"


@pytest.mark.parametrize("meta", [TEXT, PDF], ids=["text file", "PDF"])
def test_asking_for_comments_takes_googles_read(served, fake, meta):
    fake.answers[MD] = meta
    fake.answers[RFC] = copy.deepcopy(RENDERED_TEXT)
    got = result_of("read_file_content", fileId=meta["id"], includeComments=True)
    assert fake.calls == [details_call(meta), rendering_call(meta, includeComments=True)]
    assert got["fileContent"] == RENDERED_TEXT["fileContent"] and got["replaceable"] == NoToken.RENDERING.value
    assert list(got)[0] == "content_origin" and "etag" not in got


def test_text_that_is_not_utf8_is_googles_rendering(served, fake):
    fake.answers[MD] = details(fileSize="3")
    fake.answers[DL] = bytes_of(b"\xff\xfe\x00")
    fake.answers[RFC] = copy.deepcopy(RENDERED_TEXT)
    got = result_of("read_file_content", fileId=TEXT["id"])
    assert got == {"content_origin": server.THIRD_PARTY, **RENDERED_TEXT, "replaceable": NoToken.NOT_UTF8.value}
    assert fake.calls == [details_call(TEXT), bytes_call(TEXT), rendering_call(TEXT)]


# ── A text file too large for a tool call ──────────────────────────────────────────────────────

@pytest.mark.parametrize("size, build, way", [
    (TOOL_CALL_TEXT_DOWNLOAD_LIMIT + 1, "starts", "download"),
    (MAX, "starts", "download"),
    (MAX + 1, "starts", "link"),
    (TOOL_CALL_TEXT_DOWNLOAD_LIMIT + 1, "none", "link"),
    (TOOL_CALL_TEXT_DOWNLOAD_LIMIT + 1, "does not start", "link"),
])
def test_a_text_file_too_large_to_read_points_the_right_way(served, fake, rig_of, size, build, way):
    rig = cli(rig_of) if build == "starts" else no_start(rig_of) if build == "does not start" else None
    fake.answers[MD] = details(fileSize=str(size))
    said = refusal("read_file_content", fileId=TEXT["id"])
    tail = server.BY_DOWNLOAD if way == "download" else server.BY_LINK.format(link=TEXT["viewUrl"])
    assert said == server.TEXT_TOO_LARGE.format(size=size) + tail
    assert fake.calls == [details_call(TEXT)]
    if rig is not None:
        assert rig.transfers() == []


def test_a_text_file_at_the_tool_calls_limit_is_read(served, fake):
    fake.answers[MD] = details(fileSize=str(TOOL_CALL_TEXT_DOWNLOAD_LIMIT))
    fake.answers[DL] = bytes_of(b"a" * TOOL_CALL_TEXT_DOWNLOAD_LIMIT)
    assert result_of("read_file_content", fileId=TEXT["id"])["replaceable"] == NoToken.PARTIAL.value
    assert [call[0] for call in fake.calls] == [MD, DL]


# ── Downloads ──────────────────────────────────────────────────────────────────────────────────

@routes
def test_a_download_publishes_the_bytes_google_gave(served, fake, rig_of, handoff, route):
    rig = on(route, rig_of)
    fake.answers[MD] = details()
    gave(route, rig, fake, NOTES)
    text = served_text("download_file", fileId=TEXT["id"])
    got = json.loads(text)
    (path,) = published(handoff)
    assert path.read_bytes() == NOTES and path == Path(got["handoff_path"])
    assert path.parent.parent == handoff / "google-drive" and path.name == TEXT["title"]
    assert got == {"handoff_path": str(path), "filename": TEXT["title"], "size": 43,
                   "sha256": hashlib.sha256(NOTES).hexdigest(), "link": TEXT["viewUrl"],
                   **({"note": FALLBACK} if route == "tool call" else {}), "etag": TEXT["etag"]}
    assert list(got)[:5] == ["handoff_path", "filename", "size", "sha256", "link"] and list(got)[-1] == "etag"
    if route == "cli":
        assert fake.calls == [details_call(TEXT)] and len(rig.transfers()) == 1
        assert flags(rig.transfers()[0])["fileId"] == TEXT["id"]
    else:
        assert fake.calls == [details_call(TEXT), bytes_call(TEXT)]


@routes
@pytest.mark.parametrize("reported", ["44", "42"], ids=["fewer arrived", "more arrived"])
def test_a_short_download_is_not_published(served, fake, rig_of, handoff, route, reported):
    """Guard 5: a short download is neither published nor sent."""
    rig = on(route, rig_of)
    fake.answers[MD] = details(fileSize=reported)
    gave(route, rig, fake, NOTES)
    assert refusal("download_file", fileId=TEXT["id"]) == server.SHORT_TEXT.format(expected=reported, received=43)
    assert published(handoff) == [] and list(handoff.iterdir()) == []


def test_an_export_and_an_old_revision_say_they_were_not_checked(served, fake, rig_of, handoff):
    rig = cli(rig_of)
    rig.plan(["on", f"--revisionId={REVISION}", serves(OLD), serves(b"%PDF-1.4 an export")])
    fake.answers[MD] = [details(), DOC, details(fileSize="9999")]
    old = result_of("download_file", fileId=TEXT["id"], revisionId=REVISION)
    assert old["note"] == server.UNCHECKED and old["replaceable"] == NoToken.OLD_REVISION.value
    assert Path(old["handoff_path"]).read_bytes() == OLD
    export = result_of("download_file", fileId=DOC["id"])
    assert export["note"] == server.UNCHECKED and export["replaceable"] == NoToken.EXPORT.value
    # An older revision is not held to the size Drive reports for the current version.
    old = result_of("download_file", fileId=TEXT["id"], revisionId=REVISION)
    assert old["size"] == 35 and old["note"] == server.UNCHECKED
    assert [flags(arguments).get("revisionId") for arguments in rig.transfers()] == [REVISION, None, REVISION]
    assert len(published(handoff)) == 3


def test_a_google_file_of_another_kind_is_not_held_to_its_reported_size(served, fake, handoff):
    fake.answers[MD] = details(DOC, mimeType=SLIDES, fileSize=str(MAX + 1))
    fake.answers[DL] = bytes_of(b"an export of the slides")
    got = result_of("download_file", fileId=DOC["id"])
    assert got["size"] == len(b"an export of the slides") and got["note"] == f"{FALLBACK} {server.UNCHECKED}"
    assert fake.calls == [details_call(DOC), bytes_call(DOC)] and len(published(handoff)) == 1


@routes
def test_a_download_of_unreported_size_is_refused_before_it_is_made(served, fake, rig_of, handoff, route):
    """Guard 5: with no size from Drive, bytes that arrived short could not be told apart, so nothing is downloaded."""
    rig = on(route, rig_of)
    fake.answers[MD] = details(fileSize=None)
    gave(route, rig, fake, NOTES)
    assert refusal("download_file", fileId=TEXT["id"]) == server.NO_SIZE.format(link=TEXT["viewUrl"])
    assert fake.calls == [details_call(TEXT)] and published(handoff) == [] and list(handoff.iterdir()) == []
    if rig is not None:
        assert rig.transfers() == []


def test_an_export_or_an_older_revision_needs_no_reported_size(served, fake, rig_of, handoff):
    """The nearest the refusal lets through: an export and an older revision are judged by what arrived."""
    rig = cli(rig_of)
    rig.plan(["on", f"--revisionId={REVISION}", serves(OLD), serves(b"%PDF-1.4 an export")])
    fake.answers[MD] = [details(fileSize=None), details(DOC, fileSize=None)]
    assert result_of("download_file", fileId=TEXT["id"], revisionId=REVISION)["note"] == server.UNCHECKED
    assert result_of("download_file", fileId=DOC["id"])["note"] == server.UNCHECKED
    assert len(published(handoff)) == 2


def test_a_download_that_failed_without_words_says_so(served, fake, rig_of, handoff):
    """The program ended well and left no file: no words of its own, so the plugin's sentence."""
    rig = cli(rig_of)
    rig.plan(["write", OUT, CLI_DOWNLOADED])
    fake.answers[MD] = details()
    assert refusal("download_file", fileId=TEXT["id"]) == server.DOWNLOAD_QUIET
    assert len(rig.transfers()) == 1 and published(handoff) == []


def test_an_export_by_tool_call_says_both(served, fake):
    fake.answers[MD] = DOC
    fake.answers[DL] = bytes_of(b"%PDF-1.4 an export")
    got = result_of("download_file", fileId=DOC["id"])
    assert got["note"] == f"{FALLBACK} {server.UNCHECKED}" and got["replaceable"] == NoToken.EXPORT.value


@routes
def test_over_the_handoff_limit_refuses_before_downloading(served, fake, rig_of, handoff, route):
    rig = on(route, rig_of)
    fake.answers[MD] = details(PDF, fileSize=str(MAX + 1))
    assert refusal("download_file", fileId=PDF["id"]) == server.TOO_BIG.format(size=MAX + 1, link=PDF["viewUrl"])
    assert fake.calls == [details_call(PDF)] and published(handoff) == []
    if rig is not None:
        assert rig.transfers() == []


def test_at_the_handoff_limit_the_download_is_tried(served, fake, rig_of):
    """The nearest the refusal lets through: a file of exactly 25,000,000 bytes is downloaded."""
    rig = cli(rig_of)
    rig.plan(["write", ERR, NOT_FOUND], ["exit", 1])
    fake.answers[MD] = details(PDF, fileSize=str(MAX))
    with pytest.raises(DownloadFailed):
        served_text("download_file", fileId=PDF["id"])
    assert len(rig.transfers()) == 1


def test_what_drive_reports_does_not_refuse_an_export_or_an_older_revision(served, fake, rig_of, handoff):
    """The reported size is the current version's own: an export or an older revision is judged by what arrived."""
    rig = cli(rig_of)
    rig.plan(["on", f"--revisionId={REVISION}", serves(OLD), serves(b"%PDF-1.4 an export")])
    fake.answers[MD] = [details(fileSize=str(MAX * 2)), details(DOC, fileSize=str(MAX * 2))]
    assert result_of("download_file", fileId=TEXT["id"], revisionId=REVISION)["size"] == 35
    assert result_of("download_file", fileId=DOC["id"])["size"] == len(b"%PDF-1.4 an export")
    assert len(rig.transfers()) == 2 and len(published(handoff)) == 2


@pytest.mark.parametrize("build", ["does not start", "changed after it was chosen"])
def test_the_token_follows_the_route_that_carried_the_download(served, fake, rig_of, monkeypatch, build):
    """An 8 MB file the tool call carried cannot be uploaded back by tool call: no token."""
    size = 8_000_000
    if build == "does not start":
        no_start(rig_of)
    else:
        rig = cli(rig_of)                           # route() chose it; its first run never started
        ensure = rig.builds.ensure

        def chosen_then_changed(**kwargs):
            got = ensure(**kwargs)
            rig.program.write_bytes(rig.program.read_bytes() + b"\n# changed\n")
            return got
        monkeypatch.setattr(rig.builds, "ensure", chosen_then_changed)
    fake.answers[MD] = details(fileSize=str(size))
    fake.answers[DL] = bytes_of(b"a" * size)
    got = result_of("download_file", fileId=TEXT["id"])
    assert got["replaceable"] == NoToken.TOO_LARGE.value and "etag" not in got
    assert got["note"] == FALLBACK_NOTE.format(reason=NO_START) and got["size"] == size
    assert [call[0] for call in fake.calls] == [MD, DL]


def test_a_download_the_tool_call_can_upload_back_has_its_token(served, fake, rig_of):
    """The nearest case the route rule lets through: at the tool call's upload limit, and 8 MB by the CLI."""
    fake.answers[MD] = details(fileSize=str(TOOL_CALL_UPLOAD_LIMIT))
    fake.answers[DL] = bytes_of(b"a" * TOOL_CALL_UPLOAD_LIMIT)
    assert result_of("download_file", fileId=TEXT["id"])["etag"] == TEXT["etag"]


def test_eight_megabytes_by_the_cli_has_its_token(served, fake, rig_of):
    rig = cli(rig_of)
    rig.plan(["size", "destinationPath", 8_000_000], ["write", 1, "{}"])
    fake.answers[MD] = details(fileSize="8000000")
    got = result_of("download_file", fileId=TEXT["id"])
    assert got["etag"] == TEXT["etag"] and "note" not in got


class ReadSpy:
    """`open` in file_bytes, noting every read of a file it opened."""

    def __init__(self):
        self.reads: list[tuple] = []

    def __call__(self, path, mode="r", *args, **kwargs):
        spy, opened = self, open(path, mode, *args, **kwargs)

        class Spied:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                opened.close()

            def fileno(self):
                return opened.fileno()

            def read(self, *how):
                spy.reads.append(how)
                return opened.read(*how)
        return Spied()


def test_an_export_over_the_limit_is_not_published(served, fake, handoff):
    # A Google Doc reports 1230 bytes; its export arrives by tool call one byte over the limit.
    fake.answers[MD] = DOC
    fake.answers[DL] = bytes_of(b"a" * (MAX + 1))
    assert refusal("download_file", fileId=DOC["id"]) == server.TOO_BIG.format(size=MAX + 1, link=DOC["viewUrl"])
    assert published(handoff) == []


def test_an_older_revision_over_the_limit_is_not_read_or_published(served, fake, rig_of, handoff, monkeypatch):
    rig = cli(rig_of)
    spy = ReadSpy()
    monkeypatch.setattr(file_bytes, "open", spy, raising=False)
    rig.plan(["size", "destinationPath", MAX + 1], ["write", 1, "{}"])
    fake.answers[MD] = [details(), details()]
    said = refusal("download_file", fileId=TEXT["id"], revisionId=REVISION)
    assert said == server.TOO_BIG.format(size=MAX + 1, link=TEXT["viewUrl"])
    assert spy.reads == [] and published(handoff) == []
    # The spy sees a read: one of 35 bytes is read and handed over.
    rig.plan(*serves(OLD))
    assert result_of("download_file", fileId=TEXT["id"], revisionId=REVISION)["size"] == 35
    assert spy.reads == [(35,)] and len(published(handoff)) == 1


@pytest.mark.parametrize("meta, asked, sent, name", [
    (DOC, "", PDF_TYPE, "Meeting notes.pdf"),
    (DOC, DOCX, DOCX, "Meeting notes.docx"),
    (DOC, "text/plain", "text/plain", "Meeting notes.txt"),
    (SHEET, "", XLSX, "Trip plan.xlsx"),
    (SHEET, PDF_TYPE, PDF_TYPE, "Trip plan.pdf"),
    (SHEET, "text/csv", "text/csv", "Trip plan.csv"),
])
def test_a_google_doc_downloads_as_an_export_with_the_right_extension(served, fake, handoff, meta, asked, sent, name):
    fake.answers[MD] = meta
    fake.answers[DL] = bytes_of(b"an export")
    got = result_of("download_file", fileId=meta["id"], exportMimeType=asked)
    assert fake.calls == [details_call(meta), bytes_call(meta, exportMimeType=sent)]
    assert got["filename"] == name and [path.name for path in published(handoff)] == [name]


def test_a_google_doc_by_the_cli_is_an_export_too(served, fake, rig_of):
    rig = cli(rig_of)
    rig.plan(*serves(b"an export"))
    fake.answers[MD] = DOC
    assert result_of("download_file", fileId=DOC["id"])["filename"] == "Meeting notes.pdf"
    assert flags(rig.transfers()[0])["exportMimeType"] == PDF_TYPE


@pytest.mark.parametrize("meta, asked", [(DOC, "text/csv"), (SHEET, DOCX), (DOC, "image/png")])
def test_an_export_type_that_kind_has_not_is_refused_with_the_list(served, fake, handoff, meta, asked):
    fake.answers[MD] = meta
    said = refusal("download_file", fileId=meta["id"], exportMimeType=asked)
    assert said == server.EXPORT_TYPES.format(types=", ".join(server.drive_shape.EXPORTS[meta["mimeType"]]))
    assert fake.calls == [details_call(meta)] and published(handoff) == []


# ── Guard 6: a read never answers Google; allow_reading answers that one read once ─────────────

@pytest.mark.parametrize("how", ["read_file_content a text file", "read_file_content a PDF",
                                 "download_file by tool call", "download_file by the CLI"])
def test_an_ordinary_read_never_answers_google(served, fake, rig_of, handoff, how):
    rig = cli(rig_of) if how.endswith("CLI") else None
    meta = PDF if how.endswith("PDF") else TEXT
    fake.answers[MD] = meta
    fake.answers[RFC] = RENDERED_PDF
    if rig is not None:
        rig.plan(*serves(NOTES))
    else:
        fake.answers[DL] = bytes_of(NOTES)
    served_text(how.split()[0], fileId=meta["id"])
    assert fake.calls and all(confirm == "none" for _, _, confirm in fake.calls)
    if rig is not None:
        assert rig.stdins() == [""] and len(fake.calls) == 1


@pytest.mark.parametrize("tool, route", [("read_file_content", "tool call"), ("download_file", "tool call"),
                                         ("download_file", "cli")])
def test_a_prompt_on_the_details_is_relayed_before_any_byte_read(served, fake, rig_of, handoff, tool, route):
    rig = on(route, rig_of)
    if rig is not None:
        rig.plan(*serves(NOTES))
    fake.answers[MD] = asks(MD, {"fileId": TEXT["id"]})
    got = result_of(tool, fileId=TEXT["id"])
    arguments = {"fileId": TEXT["id"], **({"includeComments": False} if tool == "read_file_content" else {})}
    assert got == {"status": "needs_permission", "message": server.NEEDS_PERMISSION, "tool": tool,
                   "arguments": arguments}
    assert fake.calls == [details_call(TEXT)] and published(handoff) == []
    if rig is not None:
        assert rig.starts() == []


@pytest.mark.parametrize("tool, meta, asked", [("read_file_content", TEXT, DL), ("read_file_content", PDF, RFC),
                                               ("download_file", TEXT, DL)])
def test_a_prompt_on_the_byte_read_is_relayed_and_not_made_again(served, fake, handoff, tool, meta, asked):
    fake.answers[MD] = meta
    fake.answers[asked] = asks(asked, {"fileId": meta["id"]})
    got = result_of(tool, fileId=meta["id"])
    assert got["status"] == "needs_permission" and got["tool"] == tool
    assert fake.calls == [details_call(meta), (asked, {"fileId": meta["id"]}, "none")]
    assert published(handoff) == []


def test_on_the_cli_a_prompt_is_a_failed_run(served, fake, rig_of, handoff):
    """The CLI's stdin holds no answer, so Google's prompt ends the run in an error: nothing else is tried."""
    rig = cli(rig_of)
    rig.plan(["write", ERR, NOT_FOUND], ["exit", 1])
    fake.answers[MD] = details()
    assert refusal("download_file", fileId=TEXT["id"]) == NOT_FOUND
    assert len(rig.transfers()) == 1 and rig.stdins() == [""]
    assert fake.calls == [details_call(TEXT)] and published(handoff) == []


def allowed(tool: str, arguments: dict) -> str:
    return run(server.allow_reading, tool=tool, arguments=arguments)


@pytest.mark.parametrize("how", ["get_file_metadata", "read_file_content a text file", "read_file_content a PDF",
                                 "download_file by tool call", "download_file by the CLI"])
def test_allow_reading_runs_that_one_read_once(served, fake, rig_of, handoff, how):
    rig = cli(rig_of) if how.endswith("CLI") else None
    tool = how.split()[0]
    meta = PDF if how.endswith("PDF") else TEXT
    fake.answers[MD] = copy.deepcopy(meta)
    fake.answers[RFC] = RENDERED_PDF
    if rig is not None:
        rig.plan(*serves(NOTES))
    else:
        fake.answers[DL] = bytes_of(NOTES)
    got = json.loads(allowed(tool, {"fileId": meta["id"]}))
    assert fake.calls and all(confirm == "once" for _, _, confirm in fake.calls)
    if tool == "get_file_metadata":
        assert fake.calls == [(MD, {"fileId": meta["id"]}, "once")] and got["contentSnippet"] == meta["contentSnippet"]
    elif tool == "read_file_content":
        assert fake.calls == [details_call(meta, "once"), (DL if meta is TEXT else RFC, {"fileId": meta["id"]}, "once")]
    elif rig is not None:
        assert fake.calls == [details_call(meta, "once")] and rig.stdins() == [ALLOW_ONCE]
    else:
        assert fake.calls == [details_call(meta, "once"), bytes_call(meta, "once")]
    if tool == "download_file":
        assert got["etag"] == TEXT["etag"] and len(published(handoff)) == 1


def test_allow_reading_takes_what_the_relayed_read_gave(served, fake):
    fake.answers[MD] = [asks(MD, {}), details()]
    fake.answers[DL] = bytes_of(NOTES)
    relayed = result_of("read_file_content", fileId=TEXT["id"])
    fake.calls.clear()
    got = json.loads(allowed(relayed["tool"], relayed["arguments"]))
    assert got["text"] == NOTES.decode() and got["etag"] == TEXT["etag"]
    assert fake.calls == [details_call(TEXT, "once"), bytes_call(TEXT, "once")]


@pytest.mark.parametrize("tool, arguments, said", [
    ("search_files", {"query": "x"}, "'search_files' cannot be allowed here: tool must be read_file_content,"
                                     " get_file_metadata or download_file, as the blocked read named it."),
    ("download_file", {"fileId": TEXT["id"], "notAnArgument": 1},
     "download_file does not take notAnArgument; pass the arguments the blocked read returned."),
    ("read_file_content", {"fileId": TEXT["id"], "confirm": "once"},
     "read_file_content does not take confirm; pass the arguments the blocked read returned."),
    ("read_file_content", {}, "The arguments do not fit read_file_content, so nothing was asked or read:"),
    ("download_file", {"fileId": 5}, "The arguments do not fit download_file, so nothing was asked or read:"),
])
def test_allow_reading_refuses_before_any_call(served, fake, rig_of, tool, arguments, said):
    rig = cli(rig_of)
    with pytest.raises(ValueError) as refused:
        allowed(tool, arguments)
    assert str(refused.value).startswith(said)
    assert fake.calls == [] and rig.starts() == []
