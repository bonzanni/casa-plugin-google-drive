"""The two sharing tools, each behind Casa's tap: share_file and share_file_by_link.

Google's server is `Drive` (tests/test_server_writes.py), which answers get_file_metadata by file ID, behind the
real sign-in (`served`). What is checked is where a share leaves the plugin: the calls Google's server received,
with their arguments, and the text the agent gets. One test sends the shares through Drive's real client, built
from drive_config, to the library's local stand-in for Google's server.
"""
import copy
import dataclasses

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from casa_google_signin import GoogleMcp, GoogleSignInNeeded, GoogleUnavailable, GoogleWriteUnconfirmed

import server
from drive_config import CONFIG
from helpers import run
from outcomes import CHECK_LINE, NotDone
from test_server_writes import (EVERYONE, LINK, MD, NO_ANSWER, PEOPLE, PERSON, ROWS, TEXT, Drive, as_done, asked,
                                details_call, done, not_confirmed, not_done, people_call, recorded, refused_by_the_sdk,
                                text_of, through_the_sdk)

# The library's own fake Google MCP server (a real local endpoint) and its stand-in grant.
from signin.test_signin_google_mcp import Grant, _servers, endpoint, google  # noqa: F401

T = CONFIG.texts
SHARES = ("share_file", "share_file_by_link")
WHAT = {"share_file": "Sharing the file", "share_file_by_link": "Sharing the file by link"}

PROJECTS = recorded("get_file_metadata_at_top_of_my_drive.json")    # a folder at the top of My Drive
SHARED_FOLDER = recorded("get_file_metadata_folder.json")           # a folder inside PROJECTS
OWNED_OUTSIDE = recorded("get_file_metadata_owned_outside.json")    # owned outside, shared with the account
SHARED_PERSON = recorded("share_file_person.json")                  # {}
SHARED_LINK = recorded("share_file_link.json")                      # {shareableLink}
TOP = PROJECTS["parentId"]                                          # the ID of the top of My Drive
# A folder with an ID of Drive's older kind, which begins "0B": a folder, not a top.
OLD_FOLDER = {**SHARED_FOLDER, "id": "0BwExampleOlderFolderId0123", "title": "Old folder"}

assert TEXT["parentId"] == PROJECTS["id"] and SHARED_FOLDER["parentId"] == PROJECTS["id"]
assert TOP.startswith("0A") and "parentId" not in OWNED_OUTSIDE and SHARED_PERSON == {}
assert OWNED_OUTSIDE["externalityState"] == "OWNED_EXTERNALLY" and list(SHARED_LINK) == ["shareableLink"]

# Each tool's call for Notes.md as it is: its title, and the folder it is in.
AS_APPROVED = dict(fileId=TEXT["id"], role="reader", current_title="Notes.md", current_folder="Projects")
CALLS = {"share_file": dict(AS_APPROVED, emailAddress="jo@example.org"), "share_file_by_link": dict(AS_APPROVED)}
# What Google's share_file is sent for each of them.
SENT = {"share_file": {"fileId": TEXT["id"], "role": "reader", "emailAddress": "jo@example.org"},
        "share_file_by_link": {"fileId": TEXT["id"], "role": "reader", "permissionId": "anyoneWithLink"}}
RECEIPTS = {"share_file": SHARED_PERSON, "share_file_by_link": SHARED_LINK}


@pytest.fixture
def fake():
    """Google's Drive, holding Notes.md, the folders around it and a file owned outside."""
    drive = Drive()
    for held in (TEXT, PROJECTS, SHARED_FOLDER, OLD_FOLDER, OWNED_OUTSIDE):
        drive.files[held["id"]] = copy.deepcopy(held)
        drive.people[held["id"]] = PERSON
    return drive


def shared(fake) -> list:
    """The share_file calls Google received."""
    return [call for call in fake.calls if call[0] == "share_file"]


def at_least(role: str) -> str:
    return server.AT_LEAST.format(role=role)


# ── The sentences this task fixes ──────────────────────────────────────────────────────────────

def test_the_fixed_sentences():
    assert server.CHANGED_TEXT == ('the file is now "{title}" in "{folder}", not what was approved, so nothing was'
                                   ' shared. Read it again and ask again.')
    assert server.AT_LEAST == ("Google never lowers access someone already has: this person or link now has at"
                               " least the {role} role. get_file_permissions shows the role in force.")


# ── Guard 4: the file as approved, by title and folder, and never in the bin ───────────────────

# A change since the card was written: (what Notes.md is now, the call's arguments changed, the title and the
# folder the refusal names).
CHANGES = {
    "another title": ({}, dict(current_title="Notes.txt"), ("Notes.md", "Projects")),
    "the title in another case": ({}, dict(current_title="notes.md"), ("Notes.md", "Projects")),
    "the title with a space more": ({}, dict(current_title="Notes.md "), ("Notes.md", "Projects")),
    "renamed since": ({"title": "Notes old.md"}, {}, ("Notes old.md", "Projects")),
    "another folder": ({}, dict(current_folder="Shared folder"), ("Notes.md", "Projects")),
    "the folder in another case": ({}, dict(current_folder="projects"), ("Notes.md", "Projects")),
    "moved since": ({"parentId": SHARED_FOLDER["id"]}, {}, ("Notes.md", "Shared folder")),
    "moved to the top since": ({"parentId": TOP}, {}, ("Notes.md", "My Drive")),
    "in the bin": ({"trashed": True}, {}, ("Notes.md", "Projects")),
    # The plugin's own names for a top match no file in a folder: the folder is read and compared.
    "in a folder, said to be in My Drive": ({}, dict(current_folder="My Drive"), ("Notes.md", "Projects")),
    "in a folder, said to be in Shared with me": ({}, dict(current_folder="Shared with me"), ("Notes.md", "Projects")),
    "in an older folder, said to be in My Drive": ({"parentId": OLD_FOLDER["id"]}, dict(current_folder="My Drive"),
                                                   ("Notes.md", "Old folder")),
}

# A read the check needs, failing: (the file that cannot be read, what Google's client gives, the text after
# "Not done: ").
FAILED_READS = {
    "the folder: Google did not answer": (PROJECTS["id"], lambda: GoogleUnavailable("Google did not answer."),
                                          "Google did not answer."),
    "the folder: Google asks first": (PROJECTS["id"], asked, "Google asks first."),
    "the folder: an answer that is not data": (PROJECTS["id"], lambda: {"text": "not data"},
                                               server.UNREADABLE.format(tool=MD)),
    "the folder: the read breaks": (PROJECTS["id"], lambda: RuntimeError("broken"), "broken"),
    "the folder: no sign-in": (PROJECTS["id"], lambda: GoogleSignInNeeded("Sign in again."), "Sign in again."),
    "the file: Google did not answer": (TEXT["id"], lambda: GoogleUnavailable("Google did not answer."),
                                        "Google did not answer."),
}


@pytest.mark.parametrize("case", list(CHANGES))
@pytest.mark.parametrize("tool", SHARES)
def test_a_share_goes_out_only_for_the_file_as_approved(served, fake, tool, case):
    now, changed, (title, folder) = CHANGES[case]
    fake.files[TEXT["id"]].update(now)
    fake.answers["share_file"] = RECEIPTS[tool]
    said = not_done(tool, **{**CALLS[tool], **changed})
    assert said == "Not done: " + server.CHANGED_TEXT.format(title=title, folder=folder)
    assert shared(fake) == []
    # Read as it is now, never answering Google: the file, then the folder it is in (none for the top).
    folder_read = [] if now.get("parentId") == TOP else [details_call(fake.files[TEXT["id"]]["parentId"])]
    assert fake.calls == [details_call(TEXT["id"]), *folder_read]


@pytest.mark.parametrize("case", list(FAILED_READS))
@pytest.mark.parametrize("tool", SHARES)
def test_a_share_whose_file_or_folder_cannot_be_read_goes_out_never(served, fake, tool, case):
    file_id, fails, words = FAILED_READS[case]
    fake.files[file_id] = fails()
    fake.answers["share_file"] = RECEIPTS[tool]
    assert not_done(tool, **CALLS[tool]) == f"Not done: {words}"
    assert shared(fake) == []
    assert all(confirm == "none" for _, _, confirm in fake.calls)


# Details that describe another file or folder (the gate on Tasks 11 to 15, round 1): (the ID asked about,
# what Google answers for it). Each answer carries the very title the card names.
OTHER_DETAILS = {
    "the file: another file of that title, in that folder": (TEXT["id"], dict(TEXT, id=OWNED_OUTSIDE["id"])),
    "the folder: another folder of that title": (PROJECTS["id"], dict(SHARED_FOLDER, title="Projects")),
}


@pytest.mark.parametrize("case", list(OTHER_DETAILS))
@pytest.mark.parametrize("tool", SHARES)
def test_a_share_whose_details_describe_another_file_goes_out_never(served, fake, tool, case):
    """The title and the folder would match what was approved; they are another file's, so they prove nothing
    about the file the share would go out for."""
    asked_about, answer = OTHER_DETAILS[case]
    assert answer["id"] != asked_about and answer["title"] == CALLS[tool][
        "current_title" if asked_about == TEXT["id"] else "current_folder"]
    fake.files[asked_about] = answer
    fake.answers["share_file"] = RECEIPTS[tool]
    said = not_done(tool, **CALLS[tool])
    assert said == f"Not done: Google's answer about {asked_about} described another file, so nothing was done."
    assert said == "Not done: " + server.WRONG_FILE.format(fileId=asked_about)
    assert shared(fake) == []
    assert fake.calls == [details_call(TEXT["id"]), details_call(PROJECTS["id"])][:1 if asked_about == TEXT["id"] else 2]


@pytest.mark.parametrize("tool", SHARES)
def test_the_file_as_approved_is_shared_once_after_the_two_reads(served, fake, tool):
    fake.answers["share_file"] = RECEIPTS[tool]
    done(tool, **CALLS[tool])
    # The file, its folder, the share (Google's prompt answered once: the tap was the consent), the look after.
    assert fake.calls == [details_call(TEXT["id"]), details_call(PROJECTS["id"]), ("share_file", SENT[tool], "once"),
                          details_call(TEXT["id"])]


@pytest.mark.parametrize("tool", SHARES)
def test_a_file_in_an_older_folder_is_in_that_folder(served, fake, tool):
    """A parent ID beginning "0B" is a folder: read, and matched by its title."""
    fake.files[TEXT["id"]]["parentId"] = OLD_FOLDER["id"]
    fake.answers["share_file"] = RECEIPTS[tool]
    done(tool, **{**CALLS[tool], "current_folder": "Old folder"})
    assert fake.calls[:3] == [details_call(TEXT["id"]), details_call(OLD_FOLDER["id"]),
                              ("share_file", SENT[tool], "once")]


@pytest.mark.parametrize("tool", SHARES)
def test_the_approved_title_and_folder_are_never_sent_to_google(served, fake, tool):
    fake.answers["share_file"] = RECEIPTS[tool]
    done(tool, **CALLS[tool])
    for name, arguments, _ in fake.calls:
        assert not {"current_title", "current_folder"} & set(arguments), name


# What a file at the top is in: (the file's details, the folder that is its place).
TOPS = {
    "at the top of My Drive": (PROJECTS, "My Drive"),
    "in no folder": ({k: v for k, v in TEXT.items() if k != "parentId"}, "My Drive"),
    "owned outside, in no folder": (OWNED_OUTSIDE, "Shared with me"),
    "owned outside, at the top of My Drive": ({**OWNED_OUTSIDE, "parentId": TOP}, "Shared with me"),
}


@pytest.mark.parametrize("case", list(TOPS))
@pytest.mark.parametrize("tool", SHARES)
def test_a_file_at_the_top_is_named_by_its_place(served, fake, tool, case):
    details, place = TOPS[case]
    fake.files[details["id"]] = copy.deepcopy(details)
    fake.answers["share_file"] = RECEIPTS[tool]
    call = {**CALLS[tool], "fileId": details["id"], "current_title": details["title"]}
    # The other place, no folder, or a folder's title is not where it is.
    for elsewhere in sorted({"My Drive", "Shared with me", "", "Projects"} - {place}):
        fake.calls.clear()
        said = not_done(tool, **{**call, "current_folder": elsewhere})
        assert said == "Not done: " + server.CHANGED_TEXT.format(title=details["title"], folder=place)
        assert fake.calls == [details_call(details["id"])]          # a top is not read: it is not a folder's title
    fake.calls.clear()
    done(tool, **{**call, "current_folder": place})
    assert [c for c in fake.calls if c[0] == MD][:1] == [details_call(details["id"])]
    assert shared(fake) == [("share_file", {**SENT[tool], "fileId": details["id"]}, "once")]


# ── Guard 4: no permission the card does not show ──────────────────────────────────────────────

def schema_of(tool: str) -> dict:
    return next(t for t in run(server.mcp.list_tools) if t.name == tool).input_schema


def offered_anyway(fake, tool: str, call: dict, extra: list[tuple[str, str]]) -> list[str]:
    """`tool` called through the SDK with each argument of `extra` added, Google ready to take the share: the
    shares Google received are checked first (where a permission the card does not show would do harm), then
    what each call was told."""
    fake.answers["share_file"] = [copy.deepcopy(RECEIPTS[tool]) for _ in extra]
    told = []
    for name, value in extra:
        try:
            run(server.mcp.call_tool, name=tool, arguments={**call, name: value})
            told.append("")
        except ToolError as refused:
            told.append(str(refused))
    assert shared(fake) == []
    assert fake.calls == []
    return told


@pytest.mark.parametrize("recipient", [dict(emailAddress="jo@example.org"), dict(chatSpaceId="spaces/AAAAexample")])
@pytest.mark.parametrize("expiry", [{}, dict(expirationTime="2027-01-31T00:00:00Z")])
def test_share_file_never_sends_a_permission_id(served, fake, recipient, expiry):
    call = {**AS_APPROVED, **recipient, **expiry}
    # Offered anyway, with any value, nothing reaches Google and the SDK refuses it before the tool.
    told = offered_anyway(fake, "share_file", call, [("permissionId", value) for value in ("anyoneWithLink", "12345")])
    assert all("permissionId" in said and "Extra inputs are not permitted" in said for said in told)
    # Through the SDK, as Claude Code calls it: exactly the recipient, the role and the expiry given.
    fake.answers["share_file"] = SHARED_PERSON
    through_the_sdk("share_file", call)
    assert shared(fake) == [("share_file", {"fileId": TEXT["id"], "role": "reader", **recipient, **expiry}, "once")]
    # And the card is written from a schema with no such argument.
    schema = schema_of("share_file")
    assert set(schema["properties"]) == {"fileId", "role", "current_title", "current_folder", "emailAddress",
                                         "chatSpaceId", "expirationTime"}
    assert sorted(schema["required"]) == ["current_folder", "current_title", "fileId", "role"]


@pytest.mark.parametrize("expiry", [{}, dict(expirationTime="2027-01-31T00:00:00Z")])
def test_the_link_tool_sends_only_the_link_permission(served, fake, expiry):
    call = {**AS_APPROVED, **expiry}
    extra = [("permissionId", "12345"), ("permissionId", "anyoneWithLink"), ("emailAddress", "jo@example.org"),
             ("chatSpaceId", "spaces/AAAAexample")]
    told = offered_anyway(fake, "share_file_by_link", call, extra)
    assert all(name in said and "Extra inputs are not permitted" in said for (name, _), said in zip(extra, told))
    fake.answers["share_file"] = SHARED_LINK
    through_the_sdk("share_file_by_link", call)
    assert shared(fake) == [("share_file", {"fileId": TEXT["id"], "role": "reader",
                                            "permissionId": "anyoneWithLink", **expiry}, "once")]
    schema = schema_of("share_file_by_link")
    assert set(schema["properties"]) == {"fileId", "role", "current_title", "current_folder", "expirationTime"}
    assert sorted(schema["required"]) == ["current_folder", "current_title", "fileId", "role"]


# ── Exactly one recipient, whole on the card ───────────────────────────────────────────────────

@pytest.mark.parametrize("recipients", [{}, dict(emailAddress="", chatSpaceId=""),
                                        dict(emailAddress="jo@example.org", chatSpaceId="spaces/AAAAexample")],
                         ids=["none", "both empty", "both"])
def test_one_recipient_exactly(served, fake, recipients):
    assert not_done("share_file", **AS_APPROVED, **recipients) == f"Not done: {server.ONE_RECIPIENT}"
    assert fake.calls == []


def test_a_long_address_is_refused(served, fake):
    longest = "j" * (100 - len("@example.org")) + "@example.org"
    assert len(longest) == 100
    said = not_done("share_file", **AS_APPROVED, emailAddress=longest + "x")
    assert said == f"Not done: {server.ADDRESS_TOO_LONG}"
    assert fake.calls == []
    fake.answers["share_file"] = SHARED_PERSON
    done("share_file", **AS_APPROVED, emailAddress=longest)
    assert shared(fake) == [("share_file", {"fileId": TEXT["id"], "role": "reader", "emailAddress": longest}, "once")]


# ── The gate ───────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool", SHARES)
def test_signed_out_a_share_is_not_done_and_nothing_leaves(served, fake, tool):
    assert served.erase()["erasure"] == "complete"
    assert not_done(tool, **CALLS[tool]) == f"Not done: {T.require_not_connected}"
    assert refused_by_the_sdk(tool, CALLS[tool]) == (
        f"Error executing tool {tool}: Not done: {T.require_not_connected}")
    assert fake.calls == [] and server._google is None


@pytest.mark.parametrize("tool", SHARES)
def test_a_share_asks_the_gate_before_it_reads(served, fake, tool, monkeypatch):
    monkeypatch.setattr(server._signin, "require", lambda: (_ for _ in ()).throw(ValueError("stop")))
    assert not_done(tool, **CALLS[tool]) == "Not done: stop"
    assert fake.calls == []


# ── Guard 3: done only on the share's receipt, sent once ───────────────────────────────────────

@pytest.mark.parametrize("role", ["commenter", "writer"])
@pytest.mark.parametrize("tool", SHARES)
def test_a_share_says_at_least_that_role(served, fake, tool, role):
    fake.answers["share_file"] = RECEIPTS[tool]
    got = done(tool, **{**CALLS[tool], "role": role})
    # Google is sent the role the card shows, and no other.
    assert shared(fake) == [("share_file", {**SENT[tool], "role": role}, "once")]
    assert got == as_done(RECEIPTS[tool], note=at_least(role))
    assert got["note"] == ("Google never lowers access someone already has: this person or link now has at least"
                           f" the {role} role. get_file_permissions shows the role in force.")
    assert (tool == "share_file_by_link") == ("shareableLink" in got)
    assert got.get("shareableLink", SHARED_LINK["shareableLink"]) == SHARED_LINK["shareableLink"]


@pytest.mark.parametrize("answer, tool", [({"text": "x"}, "share_file"), ({}, "share_file_by_link"),
                                          (SHARED_LINK, "share_file"), ({"shareableLink": ""}, "share_file_by_link"),
                                          ({"shareableLink": 5}, "share_file_by_link")])
def test_a_share_without_its_receipt_is_not_confirmed(served, fake, answer, tool):
    fake.answers["share_file"] = copy.deepcopy(answer)
    said = not_confirmed(tool, **CALLS[tool])
    assert said == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}"
    assert shared(fake) == [("share_file", SENT[tool], "once")]
    assert fake.calls[-1][0] == "share_file"            # nothing read afterwards changes it


@pytest.mark.parametrize("row", list(ROWS))
@pytest.mark.parametrize("tool", SHARES)
def test_a_share_google_did_not_answer_is_not_confirmed_and_sent_once(served, fake, tool, row):
    answer, kind, words = ROWS[row]
    fake.answers["share_file"] = answer()
    with pytest.raises(kind) as raised:
        text_of(tool, **CALLS[tool])
    if kind is NotDone:
        assert str(raised.value) == f"Not done: {WHAT[tool]}.{words}"
    else:
        assert str(raised.value) == f"Not confirmed: {WHAT[tool]}.{words} {CHECK_LINE}"
    assert shared(fake) == [("share_file", SENT[tool], "once")]
    assert fake.calls[-1][0] == "share_file"


@pytest.mark.parametrize("tool", SHARES)
def test_an_unanswered_share_is_not_confirmed_and_never_sent_again(served, fake, tool):
    fake.answers["share_file"] = [GoogleWriteUnconfirmed("Nothing confirms it."), RECEIPTS[tool]]
    assert not_confirmed(tool, **CALLS[tool]) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}"
    assert len(shared(fake)) == 1


@pytest.mark.parametrize("tool", SHARES)
def test_a_share_google_did_not_answer_is_not_confirmed_under_drives_own_configuration(
        served, fake, google, endpoint, monkeypatch, tool):  # noqa: F811
    """drive_config end to end: Google's 503 on the share reaches Drive's real client, whose list of writing
    tools makes it "not confirmed". Said "not done", the share would be asked for again."""
    config = dataclasses.replace(CONFIG, mcp=dataclasses.replace(CONFIG.mcp, url=google.url))
    client = GoogleMcp(Grant(endpoint, config), config, timeout=5.0)

    class SharesReachGoogle:
        async def call(self, name, arguments, *, confirm="none"):
            if name in (MD, PEOPLE):
                return await fake.call(name, arguments, confirm=confirm)
            return await client.call(name, arguments, confirm=confirm)

    monkeypatch.setattr(server._signin, "google_mcp", lambda **_: SharesReachGoogle())
    google.fault("tools/call", "status", status=503, body=b"busy")
    assert not_confirmed(tool, **CALLS[tool]) == f"Not confirmed: {WHAT[tool]}.{NO_ANSWER} {CHECK_LINE}"
    assert [(request["payload"]["params"]["name"], request["payload"]["params"]["arguments"])
            for request in google.calls()] == [("share_file", SENT[tool])]


@pytest.mark.parametrize("tool", SHARES)
def test_a_share_says_who_can_open_the_file_now(served, fake, tool):
    fake.answers["share_file"] = RECEIPTS[tool]
    fake.files[TEXT["id"]] = [copy.deepcopy(TEXT), {**TEXT, "externalityState": "SHARED_EXTERNALLY"}]
    fake.people[TEXT["id"]] = PERSON if tool == "share_file" else LINK
    got = done(tool, **CALLS[tool])
    who = EVERYONE if tool == "share_file" else "anyone with the link (reader), operator operator@example.com (owner)"
    assert got["outside"] == server.OUTSIDE_SHARED.format(who=who)
    assert fake.calls[-3:] == [("share_file", SENT[tool], "once"), details_call(TEXT["id"]), people_call(TEXT["id"])]


@pytest.mark.parametrize("tool", SHARES)
def test_the_tools_say_they_are_behind_a_tap_and_what_done_means(served, tool):
    described = next(t for t in run(server.mcp.list_tools) if t.name == tool).description
    assert "Protected: requires the user's tap-approval." in described
    assert "at least" in described and "Not confirmed:" in described and "Not done:" in described
