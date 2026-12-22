"""The tools as they are served."""
import json
from pathlib import Path

# The served tools, one set per stage: a stage adds its tools to its own set.
DRIVE_TOOLS = {
    "setup_google_drive", "google_drive_auth_collect", "erase_google_drive", "erase_google_drive_data",
    "search_files", "list_recent_files", "get_file_metadata", "get_file_permissions", "list_file_revisions",
    "list_shared_drives", "get_shared_drive_metadata", "get_folder_tree", "read_file_content", "download_file",
    "get_file_checksums", "send_file_to_chat", "create_file", "upload_file_revision", "edit_text_file", "update_file",
    "update_files", "copy_file", "trash_file", "share_file", "share_file_by_link", "allow_reading", "describe_edits",
    "add_comment_reply", "resolve_comment_thread"}
SHEETS_TOOLS = {"get_values", "get_spreadsheet", "update_values", "append_values", "update_formulas",
                "insert_dimension", "batch_clear_values", "copy_sheet_to_another_spreadsheet", "update_spreadsheet",
                "add_sheet_comment"}
DOCS_TOOLS = {"read_doc", "replace_in_doc", "add_to_doc", "add_image_to_doc", "update_doc", "comment_on_doc",
              "settle_doc_suggestions"}
SERVED = DRIVE_TOOLS | SHEETS_TOOLS | DOCS_TOOLS
NOT_SERVED = {"download_file_content", "request_access"}


def test_every_google_tool_is_served_or_listed_as_not_served():
    names = [t["name"] for t in json.loads((Path(__file__).parent / "fixtures" / "tools_list.json").read_text())["tools"]]
    assert len(names) == 18
    assert all(name in DRIVE_TOOLS or name in NOT_SERVED for name in names)
    assert {n for n in names if n not in DRIVE_TOOLS} <= NOT_SERVED
