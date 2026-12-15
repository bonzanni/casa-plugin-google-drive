"""Drive's configuration of the sign-in library: names, scopes, Google's
server and the two sentences about a change that may have been made. And
the same sign-in's configuration for Google's Sheets and Docs servers."""
import dataclasses

from casa_google_signin import EraseConfig, McpConfig, PluginConfig, ToolNames
from casa_google_signin.userinfo import account_email

# Google's tools whose call may have changed something at Google, of each of
# its three servers.
WRITING_TOOLS = frozenset({"create_file", "upload_file_revision", "update_file", "copy_file",
                           "trash_file", "share_file", "add_comment_reply", "resolve_comment_thread"})
SHEETS_WRITING = frozenset({"update_spreadsheet", "update_values", "update_formulas", "insert_dimension",
                            "copy_sheet_to_another_spreadsheet", "batch_clear_values", "append_values"})
DOCS_WRITING = frozenset({"update_doc"})

CONFIG = PluginConfig(
    product="Google Drive",
    slug="google-drive",
    env_prefix="GOOGLE_DRIVE",
    scopes=(
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/drive",
    ),
    identity=account_email,
    tools=ToolNames("setup_google_drive", "google_drive_auth_collect", "erase_google_drive",
                    "erase_google_drive_data"),
    mcp=McpConfig(
        url="https://drivemcp.googleapis.com/mcp/v1",
        server_name="Drive",
        maybe_done_tools=WRITING_TOOLS,
        check_suffix=" Look at the file or its folder before trying again.",
        unconfirmed_text="Google may have made this change, but nothing confirms it.",
        unanswered_write_is_unconfirmed=True,
        # Never a standing answer to Google: one "allow once" per call at most.
        confirm_modes=frozenset({"once"}),
    ),
    erase=EraseConfig(extra_keep=frozenset({"cli", "runs"})),
)

# Google's Sheets and Docs servers, reached with Drive's sign-in: its scopes, names and tools; only the server,
# its writing tools and what to look at before trying again are their own.
SERVICES = {
    "sheets": dataclasses.replace(CONFIG, mcp=dataclasses.replace(
        CONFIG.mcp, url="https://sheetsmcp.googleapis.com/mcp/v1", server_name="Sheets",
        maybe_done_tools=SHEETS_WRITING, check_suffix=" Read the cells before trying again.")),
    "docs": dataclasses.replace(CONFIG, mcp=dataclasses.replace(
        CONFIG.mcp, url="https://docsmcp.googleapis.com/mcp/v1", server_name="Docs",
        maybe_done_tools=DOCS_WRITING, check_suffix=" Read the document before trying again.")),
}
