"""Google's Drive answers: the one module that knows their field names.

Everything else reads a result of Google's through these functions."""
from dataclasses import dataclass

GOOGLE_PREFIX = "application/vnd.google-apps."
GOOGLE_DOC = GOOGLE_PREFIX + "document"
GOOGLE_SHEET = GOOGLE_PREFIX + "spreadsheet"
FOLDER = GOOGLE_PREFIX + "folder"

# Per Google type: the MIME type an export can be asked for, and its file extension.
EXPORTS = {
    GOOGLE_DOC: {"application/pdf": ".pdf",
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
                 "text/plain": ".txt"},
    GOOGLE_SHEET: {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
                   "application/pdf": ".pdf",
                   "text/csv": ".csv"},
}
DEFAULT_EXPORT = {GOOGLE_DOC: "application/pdf",
                  GOOGLE_SHEET: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

# Asked of every get_file_metadata so that Google reports who owns and who sees a file.
METADATA_ARGS = {"includeRichMetadata": True, "includeExternalityState": True}

ANYONE_WITH_LINK = "anyoneWithLink"


@dataclass(frozen=True)
class FileFacts:
    id: str
    title: str
    mime_type: str
    size: int | None
    etag: str | None
    parent_id: str | None
    link: str
    trashed: bool
    externality: str | None
    owner: str
    modified: str | None = None     # modifiedTime, as Google gives it


def facts(metadata: dict) -> FileFacts:
    size = metadata.get("fileSize")
    return FileFacts(
        id=metadata["id"],
        title=metadata["title"],
        mime_type=metadata["mimeType"],
        size=int(size) if size is not None else None,
        etag=metadata.get("etag"),
        parent_id=metadata.get("parentId"),
        link=metadata["viewUrl"],
        trashed=bool(metadata.get("trashed", False)),
        externality=metadata.get("externalityState"),
        owner=metadata.get("ownerName") or "",
        modified=metadata.get("modifiedTime"),
    )


def is_google_file(mime_type: str) -> bool:
    return mime_type.startswith(GOOGLE_PREFIX)


def is_folder(mime_type: str) -> bool:
    return mime_type == FOLDER


def is_text(mime_type: str) -> bool:
    return mime_type.startswith("text/") or mime_type == "application/json"


def files_of(result: dict) -> list[dict]:
    return result.get("files", [])


def next_page(result: dict) -> str:
    return result.get("nextPageToken") or ""


def people_with_access(permissions: dict) -> list[str]:
    """Every entry get_file_permissions lists, in Google's order."""
    lines = []
    for entry in permissions.get("permissions", []):
        role = entry.get("role", "")
        if entry.get("type") == "anyone":
            who = "anyone with the link"
        else:
            who = " ".join(part for part in (entry.get("displayName"), entry.get("emailAddress")) if part)
        lines.append(f"{who} ({role})")
    return lines
