"""Which route carries a file's bytes (design 6.1).

A handoff file goes through Google's CLI when this session has a build it has seen
start: the CLI streams, so the only size limit is the handoff folder's. Without one
the tool call carries it, inside its limits, and the caller is told why. Text held
in memory travels in the tool call, except an empty text: Google's tool call refuses
empty content for anything but its own file types, so an empty text or file of any
other type goes through the CLI or not at all.

Three things are decided here and nowhere else. No build is given a token before
this process has seen it start (`route`, `check_start`). The token is taken in one
place, `_transfer`, as a local that is gone when it returns. And once a run of a
transfer has started, nothing about that transfer goes to the tool call: an upload
is never sent twice, and a download that failed is not fetched another way.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from casa_google_signin import GoogleSignInNeeded, GoogleToolError, GoogleUnavailable

import casa_handoff
import cli_run
import content
import drive_shape
import outcomes
from cli_builds import NO_START, Build, BuildChanged, Builds
from cli_run import CliRun, Refused, RunDirs
from drive_shape import FileFacts
from outcomes import Outcome, Written

TOOL_CALL_UPLOAD_LIMIT = 7_000_000
TOOL_CALL_TEXT_DOWNLOAD_LIMIT = 10 * 1024 * 1024

# The runner's time limits, in seconds: for a transfer, and for the `version` run that only prints.
TRANSFER_SECONDS = 600.0
VERSION_SECONDS = 30.0

UPLOAD_LIMIT_FILE = ("This file is {size} bytes. Without Google's file-transfer program a tool call takes at most"
                     " 7,000,000 bytes, and {reason}. Run setup_google_drive to try installing it.")
UPLOAD_LIMIT_TEXT = ("This text is {size} bytes and text given inline travels in the tool call, which takes at most"
                     " 7,000,000 bytes. Put it in a file and pass handoff_path.")
EMPTY_TEXT_NEEDS_CLI = ("Google's tool call takes no empty content except for its own file types, so an empty file can"
                        " only be made with Google's file-transfer program, and {reason}. Give some text, or for an"
                        " empty Google Doc give contentMimeType application/vnd.google-apps.document and no"
                        " textContent. Run setup_google_drive to try installing it.")
EMPTY_FILE_NEEDS_CLI = ("This file is empty, and Google's tool call takes no empty content except for its own file"
                        " types, so it can only be uploaded with Google's file-transfer program, and {reason}. Run"
                        " setup_google_drive to try installing it.")
GOOGLE_TYPE_NEEDS_CONVERSION = ("Google makes a Google file of content only by converting it: give the content's own"
                                " type as contentMimeType (such as text/plain, text/csv or text/markdown, or leave it"
                                " empty) and convertToGoogleType true.")
FOLDER_HOLDS_NO_CONTENT = "A folder holds no content. To make a folder, give neither textContent nor handoff_path."
OLD_REVISION_NEEDS_CLI = "An older version can only be downloaded with Google's file-transfer program, and {reason}."
FALLBACK_NOTE = ("Moved inside the tool call because {reason}; its limits apply (7,000,000 bytes up, about 10 MB down,"
                 " no older versions).")
NOT_STAGED = "The file could not be prepared for upload on this machine ({error})."
NO_RUN_FOLDER = "The folder for this download could not be made on this machine ({error})."
NO_CONTENT = "Google's answer to the download held no content that could be read."
SIZE_DIFFERS = "Google's file-transfer program named {named} bytes for this download, and {arrived} arrived."

_ALLOW_ONCE = b"ALLOW_ONCE\n"

# A build that changed since it was chosen was not started: read as a run that is proven not to have started.
_CHANGED = CliRun(started=False, exit_code=None, stdout="", stderr="", stdout_cut=False, stderr_cut=False,
                  timed_out=False, reached=False, not_started="changed")


OTHER_FILE = "Google's answer to the download named another file, so its bytes were not used."


class DownloadFailed(ValueError):
    """The download did not come, by the route that was taken; nothing is tried another way."""


class DownloadTooBig(DownloadFailed):
    """What arrived is larger than the handoff folder takes. It was not read."""

    def __init__(self, size: int):
        super().__init__(size)
        self.size = size


class TextTooLarge(ValueError):
    """A text file larger than a tool call can download. Nothing was called."""


@dataclass(frozen=True)
class Downloaded:
    data: bytes
    route: str              # "cli" or "tool call"
    why_fallback: str       # the reason the tool call carried it; "" when the CLI did


class _NotPrepared(Exception):
    """The run folder could not be made, or the upload not written into it. Nothing was started.
    Its text names the error's class and the system's words for it, never a path."""


async def _start(builds: Builds, build: Build, command: str, flags: dict[str, str], *, token, folder: Path,
                 stdin: bytes, timeout: float) -> CliRun:
    """One run of the build, hashed directly before it. The only place a run is begun.

    A build whose file changed and one the system could not execute are noted for every
    session; a spawn that failed and a parent that was gone say nothing about the build. Nor
    does a build an erase took meanwhile: `note_start_failure` writes nothing about a file that
    is no longer there."""
    try:
        program = await asyncio.to_thread(builds.ready, build)      # it hashes the whole file
    except BuildChanged:
        await asyncio.to_thread(builds.note_start_failure, build, "its file is not the build that was chosen")
        return _CHANGED
    run = await cli_run.run(program, command, flags, token=token, run_dir=folder, stdin=stdin, timeout=timeout)
    if run.not_started == "exec":
        await asyncio.to_thread(builds.note_start_failure, build, "the system could not execute it")
    return run


async def check_start(builds: Builds, run_dirs: RunDirs, build: Build) -> bool:
    """Whether the build starts on this machine: one `version` run, with no token.

    True, and remembered, only for a run that ended well. Anything else is forgotten, so the
    next transfer runs `version` again before it takes a token. A note for every session is
    written only on evidence about the build itself: its file changed or the system could not
    execute it (`_start`), or its own `version` ended with an error status."""
    run = None
    try:
        with run_dirs.new() as folder:
            run = await _start(builds, build, "version", {}, token=None, folder=folder, stdin=b"",
                               timeout=VERSION_SECONDS)
    except (OSError, Refused):
        pass                    # no folder for the run, or a loop the runner starts nothing on
    if run is not None and run.ok:
        builds.note_started(build)
        return True
    builds.forget_started(build)
    if run is not None and run.reached and not run.timed_out and run.exit_code is not None and run.exit_code > 0:
        await asyncio.to_thread(builds.note_start_failure, build,
                                f"its version command ended with status {run.exit_code}")
    return False


async def starting(builds: Builds, run_dirs: RunDirs, build: Build | None, *, anew: bool = False) -> Build | None:
    """`build` when it starts on this machine, else the next build on disk that does; None when none does.

    Each build is tried once. A build this process has seen start is not checked again, except with
    `anew` (set-up), which checks every time and also tries a build with a start-failure note."""
    tried: set[str] = set()
    while build is not None:
        if (not anew and builds.has_started(build)) or await check_start(builds, run_dirs, build):
            return build
        tried.add(build.sha256)
        build = await asyncio.to_thread(builds.another, tried, whatever_noted=anew)
    return None


class FileBytes:
    def __init__(self, signin, google, builds: Builds, run_dirs: RunDirs):
        self._signin = signin
        self._google = google
        self._builds = builds
        self._run_dirs = run_dirs

    async def route(self) -> tuple[Build | None, str]:
        """The build that carries the next transfer, or None and the reason there is none."""
        got = await asyncio.to_thread(self._builds.ensure)      # it may wait for a lock and download
        if not isinstance(got, Build):
            return None, got.reason
        build = await starting(self._builds, self._run_dirs, got)
        return (build, "") if build is not None else (None, NO_START)

    # --- uploads of a handoff file ---

    async def create(self, *, title: str, parent_id: str, mime_type: str, convert: bool,
                     data: bytes) -> tuple[Written, str]:
        """A new file with these bytes. The text is the reason the tool call carried it, "" when the CLI did."""
        if _is_folder_type(mime_type):
            return _refused(FOLDER_HOLDS_NO_CONTENT), ""
        if data and _is_google_type(mime_type):
            return _refused(GOOGLE_TYPE_NEEDS_CONVERSION), ""
        build, reason = await self.route()
        if build is None:
            if len(data) > TOOL_CALL_UPLOAD_LIMIT:
                return _too_large(UPLOAD_LIMIT_FILE.format(size=len(data), reason=reason)), reason
            if not data:
                if not _is_google_type(mime_type):
                    return _refused(EMPTY_FILE_NEEDS_CLI.format(reason=reason)), reason
                mime_type = mime_type.lower()           # Google's own spelling of its type
            arguments = {**_new_file(title, parent_id, mime_type, convert), "base64Content": _base64(data)}
            return await self._call_write("create_file", arguments, len(data), convert, mime_type), reason
        return await self._upload(build, "create_file", _new_file_flags(title, parent_id, mime_type, convert), data,
                                  len(data), convert, mime_type), ""

    async def revise(self, *, file_id: str, etag: str, mime_type: str, data: bytes) -> tuple[Written, str]:
        """A new revision of a file with these bytes. The text is as for `create`."""
        build, reason = await self.route()
        if build is None:
            if len(data) > TOOL_CALL_UPLOAD_LIMIT:
                return _too_large(UPLOAD_LIMIT_FILE.format(size=len(data), reason=reason)), reason
            arguments = {"fileId": file_id, "etag": etag, "contentMimeType": mime_type, "base64Content": _base64(data)}
            return await self._call_write("upload_file_revision", arguments, None), reason
        flags = {"fileId": file_id, "etag": etag, "contentMimeType": mime_type}
        return await self._upload(build, "upload_file_revision", flags, data, None), ""

    # --- text held in memory: the tool call, except an empty text ---

    async def create_text(self, *, title: str, parent_id: str, mime_type: str, convert: bool, text: str) -> Written:
        size = len(text.encode("utf-8"))        # bytes, never the number of characters
        if size and _is_folder_type(mime_type):
            return _refused(FOLDER_HOLDS_NO_CONTENT)
        if size and _is_google_type(mime_type):
            return _refused(GOOGLE_TYPE_NEEDS_CONVERSION)
        if size == 0 and _is_google_type(mime_type):
            mime_type = mime_type.lower()               # Google's own spelling of its type
        elif size == 0:
            # Google's tool call refuses empty content for all but its own types; its CLI takes 0 bytes.
            build, reason = await self.route()
            if build is None:
                return _refused(EMPTY_TEXT_NEEDS_CLI.format(reason=reason))
            return await self._upload(build, "create_file", _new_file_flags(title, parent_id, mime_type, convert), b"",
                                      0, convert, mime_type)
        if size > TOOL_CALL_UPLOAD_LIMIT:
            return _too_large(UPLOAD_LIMIT_TEXT.format(size=size))
        arguments = {**_new_file(title, parent_id, mime_type, convert), "textContent": text}
        return await self._call_write("create_file", arguments, size, convert, mime_type)

    async def revise_text(self, *, file_id: str, etag: str, mime_type: str, data: bytes) -> Written:
        if len(data) > TOOL_CALL_UPLOAD_LIMIT:
            return _too_large(UPLOAD_LIMIT_TEXT.format(size=len(data)))
        arguments = {"fileId": file_id, "etag": etag, "contentMimeType": mime_type, "base64Content": _base64(data)}
        return await self._call_write("upload_file_revision", arguments, None)

    # --- downloads ---

    async def download(self, facts: FileFacts, *, export_mime: str = "", revision_id: str = "",
                       confirm: str = "none") -> Downloaded:
        """A file's bytes for the handoff folder: its current version, an export, or an older revision."""
        build, reason = await self.route()
        if build is not None:
            flags = {"fileId": facts.id, **({"exportMimeType": export_mime} if export_mime else {}),
                     **({"revisionId": revision_id} if revision_id else {})}
            try:
                # Google's prompt is answered, once, only where the caller was allowed to.
                data = await self._transfer(build, "download_file_content", flags,
                                            stdin=_ALLOW_ONCE if confirm == "once" else b"")
            except Refused as refused:
                raise DownloadFailed(str(refused)) from None
            except _NotPrepared as error:
                raise DownloadFailed(NO_RUN_FOLDER.format(error=error)) from None
            if data is not None:
                return Downloaded(data, "cli", "")
            reason = NO_START       # no run of it started: the tool call may carry this one
        if revision_id:
            raise DownloadFailed(OLD_REVISION_NEEDS_CLI.format(reason=reason))
        try:
            return Downloaded(await self._call_download(facts, export_mime, confirm), "tool call", reason)
        except (GoogleToolError, DownloadFailed) as said:
            # Google's refusal, or an answer with no content: either way it went by tool call, and why.
            raise DownloadFailed(f"{said} {FALLBACK_NOTE.format(reason=reason)}") from None

    async def text_bytes(self, facts: FileFacts, *, confirm: str = "none") -> bytes:
        """A text file's bytes, by tool call."""
        if facts.size is not None and facts.size > TOOL_CALL_TEXT_DOWNLOAD_LIMIT:
            raise TextTooLarge(facts.size)
        return await self._call_download(facts, "", confirm)

    # --- by tool call ---

    async def _call_write(self, write: str, arguments: dict, sent_bytes: int | None,
                          convert_asked: bool = False, asked_type: str = "") -> Written:
        """A write by tool call. `sent_bytes` is the size of the content a create carries, `convert_asked`
        whether Google was asked to make a Google file of it, and `asked_type` the type a create asked
        for: see `outcomes.held_to`."""
        try:
            answer = content.as_data(await self._google.call(write, arguments, confirm="once"))
        except Exception as error:
            return outcomes.of_tool_call(write, error=error)
        return outcomes.of_tool_call(write, result=answer, sent_bytes=sent_bytes, convert_asked=convert_asked,
                                     asked_type=asked_type)

    async def _call_download(self, facts: FileFacts, export_mime: str, confirm: str) -> bytes:
        arguments = {"fileId": facts.id, **({"exportMimeType": export_mime} if export_mime else {})}
        answer = content.as_data(await self._google.call("download_file_content", arguments, confirm=confirm))
        if isinstance(answer, dict) and answer.get("id", facts.id) != facts.id:     # as the details are held to it
            raise DownloadFailed(OTHER_FILE)
        try:
            return base64.b64decode(answer["content"], validate=True)
        except (KeyError, TypeError, binascii.Error):
            raise DownloadFailed(NO_CONTENT) from None

    # --- by the CLI ---

    async def _upload(self, build: Build, write: str, flags: dict[str, str], data: bytes,
                      sent_bytes: int | None, convert_asked: bool = False, asked_type: str = "") -> Written:
        """An upload through the CLI, run once. Whatever it ends as, nothing of it goes to the tool call."""
        try:
            return await self._transfer(build, write, flags, stdin=_ALLOW_ONCE, upload=data, sent_bytes=sent_bytes,
                                        convert_asked=convert_asked, asked_type=asked_type)
        except (GoogleSignInNeeded, GoogleUnavailable) as error:
            return outcomes.of_tool_call(write, error=error)            # no token: nothing was started
        except _NotPrepared as error:
            return Written(Outcome.NOT_DONE, None, NOT_STAGED.format(error=error), False, "")
        except Refused as refused:
            return outcomes.of_cli_run(write, None, refused=refused)

    async def _transfer(self, build: Build, command: str, flags: dict[str, str], *, stdin: bytes,
                        upload: bytes | None = None, sent_bytes: int | None = None, convert_asked: bool = False,
                        asked_type: str = ""):
        """One transfer through the CLI, and the one place the access token is taken.

        An upload's outcome; or a download's bytes, None when no run of it started. Raises what
        the sign-in raises when it gives no token (nothing was started, no folder made),
        `_NotPrepared`, `Refused` (nothing was started either), and for a download that failed
        after a run had started `DownloadFailed`."""
        # On the event loop, as the library's own calls to Google take it: a refresh changes one
        # object they share, with no lock, so it is never asked for from a second thread.
        token = self._signin.access_token()
        with ExitStack() as leaving:            # the run folder is removed on every way out
            try:
                folder = leaving.enter_context(self._run_dirs.new())
                carried = folder / ("download" if upload is None else "upload")
                if upload is not None:
                    carried.write_bytes(upload)                         # written and closed before any start
            except OSError as error:
                raise _NotPrepared(_named(error)) from None
            if upload is not None:
                run = await self._run(build, command, {"filePath": str(carried), **flags}, token, folder, stdin)
                # Decided here, inside the folder, by this one run. It is never run again.
                return outcomes.of_cli_run(command, run, sent_bytes=sent_bytes, convert_asked=convert_asked,
                                           asked_type=asked_type)
            flags = {**flags, "destinationPath": str(carried)}
            run = await self._run(build, command, flags, token, folder, stdin)
            if not run.started:
                return None
            if _refused_the_token(run) and _cleared(carried):
                # Google answered 401 to the token: once more, with a new one, in the same folder.
                try:
                    token = self._signin.access_token(refresh=True)         # on the loop too
                except (GoogleSignInNeeded, GoogleUnavailable) as error:
                    raise DownloadFailed(str(error)) from None
                again = await self._run(build, command, flags, token, folder, stdin)
                if not again.started:
                    raise DownloadFailed(outcomes.cli_words(run))       # what the run that did start said
                run = again
            data = _arrived(carried) if run.ok else None
            if data is None:
                raise DownloadFailed(outcomes.cli_words(run))
            named = _size_named(run)
            if named is not None and named != len(data):
                # The run's own receipt against what it left: all an export or an older version can be held to.
                raise DownloadFailed(SIZE_DIFFERS.format(named=named, arrived=len(data)))
            return data

    async def _run(self, build: Build, command: str, flags: dict[str, str], token, folder: Path,
                   stdin: bytes) -> CliRun:
        return await _start(self._builds, build, command, flags, token=token, folder=folder, stdin=stdin,
                            timeout=TRANSFER_SECONDS)


def _new_file(title: str, parent_id: str, mime_type: str, convert: bool) -> dict:
    return {"title": title, **({"parentId": parent_id} if parent_id else {}), "contentMimeType": mime_type,
            "disableConversionToGoogleType": not convert}


def _is_google_type(mime_type: str) -> bool:
    """Whether a type is one of Google's own, in any case: MIME types are case-insensitive."""
    return drive_shape.is_google_file(mime_type.lower())


def _is_folder_type(mime_type: str) -> bool:
    return drive_shape.is_folder(mime_type.lower())


def _new_file_flags(title: str, parent_id: str, mime_type: str, convert: bool) -> dict[str, str]:
    """`_new_file` as the CLI's flags."""
    return {"title": title, **({"parentId": parent_id} if parent_id else {}), "contentMimeType": mime_type,
            "disableConversionToGoogleType": "false" if convert else "true"}


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _too_large(sentence: str) -> Written:
    return Written(Outcome.NOT_DONE, None, sentence, True, "")


def _refused(sentence: str) -> Written:
    """Not done, in the plugin's own words, before anything was sent."""
    return Written(Outcome.NOT_DONE, None, sentence, True, "")


def _named(error: OSError) -> str:
    """The error's class and the system's words for it. Never its text: that holds the path."""
    return f"{type(error).__name__}: {error.strerror}"


def _refused_the_token(run: CliRun) -> bool:
    """A run that started, was not ended by the time limit, ended by its own exit with an error
    status, and whose own error line names Google's 401."""
    return (run.started and not run.timed_out and run.exit_code is not None and run.exit_code > 0
            and outcomes.cli_status(run) == 401)


def _cleared(path: Path) -> bool:
    """Whether nothing is at `path` any more: what a first attempt left there is never read as the second's."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _size_named(run: CliRun) -> int | None:
    """The `sizeBytes` of the receipt a download printed, when it is a whole number; None for anything else."""
    try:
        printed = json.loads(run.stdout)
    except (ValueError, RecursionError):
        return None
    named = printed.get("sizeBytes") if isinstance(printed, dict) else None
    return named if type(named) is int else None        # `true` is not a number of bytes


def _arrived(path: Path) -> bytes | None:
    """The file a run left at `path`, after its size on disk is looked at; None when no file is there."""
    try:
        with open(path, "rb") as file:
            size = os.fstat(file.fileno()).st_size
            if size > casa_handoff.MAX_FILE_BYTES:
                raise DownloadTooBig(size)      # not read: it can be far larger than Drive reports for the file
            return file.read(size)
    except OSError:
        return None
