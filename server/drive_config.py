"""Drive's configuration of the sign-in library: names, scopes, Google's
server and the two sentences about a change that may have been made."""
from casa_google_signin import EraseConfig, McpConfig, PluginConfig, ToolNames
from casa_google_signin.userinfo import account_email

# Google's tools whose call may have changed something at Google.
WRITING_TOOLS = frozenset({"create_file", "upload_file_revision", "update_file", "copy_file",
                           "trash_file", "share_file"})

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
