"""Google's own argument and tool descriptions, per tool, from the recorded tools/list.

Each is Google's description with its whitespace normalised; an argument that
takes Google's values or one of its objects also gets "Takes:" and those
values, or the object's fields with Google's descriptions of them (output-only
fields left out). Generated from tests/fixtures/tools_list.json, from the
repo's root, by the code below (test_every_google_tool_has_descriptions runs
it too); the module is this docstring, then `body`:

    import json, pprint

    tools = json.load(open("tests/fixtures/tools_list.json"))["tools"]
    schemas = {t["name"]: t["inputSchema"] for t in tools}

    def text(p):
        return " ".join(p.get("description", "").split())

    def takes(p, defs):
        p = {**defs.get(p.get("$ref", "").rsplit("/", 1)[-1], {}), **p}
        if p.get("type") == "array":
            return "a list of " + takes(p["items"], defs)
        if "enum" in p:
            return " | ".join(f'"{value}"' for value in p["enum"])
        if "properties" in p:
            return "{" + ", ".join(f'"{name}": {takes(f, defs)}' + (f" ({text(f)})" if text(f) else "")
                                   for name, f in p["properties"].items() if not f.get("readOnly")) + "}"
        return p["type"]

    def described(p, defs):
        own = p.get("items", p)
        return text(p).rstrip(".") + f". Takes: {takes(p, defs)}." if "$ref" in own or "enum" in own else text(p)

    arguments = {tool: {name: described(p, s.get("$defs", {}))
                        for name, p in s.get("properties", {}).items() if text(p)}
                 for tool, s in schemas.items()}
    descriptions = {t["name"]: " ".join(t["description"].split()) for t in tools}
    body = "ARGUMENTS = " + pprint.pformat(arguments, width=116, sort_dicts=False) + chr(10) * 2 + "DESCRIPTIONS = " + pprint.pformat(descriptions, width=116, sort_dicts=False)
"""

ARGUMENTS = {'add_comment_reply': {'commentId': 'Required. The ID of the comment thread to reply to. This is the same id as '
                                    'the initial comment.',
                       'fileId': 'Required. The ID of the file containing the comment thread.',
                       'replyContent': 'Required. The plain-text content of the reply. This must be non-empty.'},
 'copy_file': {'fileId': 'Required. The ID of the file to copy.',
               'parentId': 'The parent id of the newly created file. If empty, the file will be created with the '
                           'same parent as the original file.',
               'pregeneratedId': 'Optional. The pregenerated id of the newly created file, obtained from the '
                                 '`generate_ids` tool. Supported for binary/blob files; not supported for native '
                                 'Google Workspace document types.',
               'title': "The title of the newly created file. If empty, the title will be 'Copy of {original file "
                        "title}'."},
 'create_file': {'base64Content': "Optional. The base64 encoded content to upload. It's an error to set this and "
                                  '`textContent`.',
                 'content': 'Deprecated: Use `base64Content` or `textContent` instead. The content of the file '
                            'encoded as base64. The content field should always be base64 encoded regardless of '
                            'the mime type of the file.',
                 'contentMimeType': 'The mime type of the content being uploaded. Required when any type of '
                                    'content is provided.',
                 'disableConversionToGoogleType': 'Set to true to retain the passed in content mime type and not '
                                                  'convert to a Google type. For example, without this a '
                                                  '`text/plain` content mime type will be converted to to '
                                                  '`application/vnd.google-apps.document`. Has no effect for types '
                                                  'that do not have a Google equivalent.',
                 'inheritedPermissionsDisabled': 'Set to true to disable inherited permissions on the created '
                                                 'folder, restricting access to only users with direct permissions '
                                                 'on the folder.',
                 'mimeType': 'Deprecated: DO NOT USE!! Set `contentMimeType` instead.',
                 'parentId': 'The parent id of the file.',
                 'pregeneratedId': 'Optional. The pregenerated id of the file to create, obtained from the '
                                   '`generate_ids` tool. Supported for binary/blob files and folders '
                                   '(`application/vnd.google-apps.folder`); not supported for native Google '
                                   'Workspace document types. When uploading content with a pregenerated id, '
                                   '`disableConversionToGoogleType` must be set to true.',
                 'textContent': "Optional. The (UTF-8) text content to upload. It's an error to set this and "
                                '`base64Content`.',
                 'title': 'Required. The title of the file.'},
 'download_file_content': {'exportMimeType': 'Optional. For Google native files, the MIME type to export the file '
                                             'to, ignored otherwise. Defaults to text if not specified.',
                           'fileId': 'Required. The ID of the file to retrieve.',
                           'revisionId': 'Optional. The revision id for the version of the file to download. If '
                                         'not specified, the latest revision will be downloaded.'},
 'get_file_metadata': {'excludeContentSnippets': 'If `true`, the content snippet will be excluded from the '
                                                 'response. Must not be set to `true` if `snippetVerbosity` is '
                                                 'specified.',
                       'fileId': 'Required. The ID of the file to retrieve.',
                       'includeExternalityState': 'Optional. When true, also returns `externality_state`. Defaults '
                                                  'to `false`.',
                       'includeRichMetadata': 'Optional. When true, also returns `owner_name`, '
                                              '`last_modifying_user_name`, `last_modifying_user_email`, '
                                              '`visibility`, `last_commented_time`, and `publish_metadata`. '
                                              'Defaults to `false`.',
                       'snippetVerbosity': 'Optional. Set to specify how verbose the snippets should be. Defaults '
                                           'to `DETAILED` if not set. Must not be set if `excludeContentSnippets` '
                                           'is `true`. Takes: "UNSPECIFIED" | "BRIEF" | "MEDIUM" | "DETAILED" | '
                                           '"MAX_ALLOWED".'},
 'get_file_permissions': {'fileId': 'Required. The ID of the file to get permissions for.'},
 'get_shared_drive_metadata': {'sharedDriveId': 'Required. The ID of the shared drive to get.'},
 'list_file_revisions': {'fileId': 'Required. The ID of the file to list revisions for.'},
 'list_recent_files': {'excludeContentSnippets': 'If `true`, the content snippet will be excluded from the '
                                                 'response. Must not be set to `true` if `snippetVerbosity` is '
                                                 'specified.',
                       'includeExternalityState': 'Optional. When true, also returns `externality_state` for each '
                                                  'file. Defaults to `false`.',
                       'orderBy': 'The sort order for the files.',
                       'pageSize': 'The maximum number of files to return.',
                       'pageToken': 'The page token to use for pagination.',
                       'snippetVerbosity': 'Optional. Set to specify how verbose the snippets should be. Defaults '
                                           'to `DETAILED` if not set. Must not be set if `excludeContentSnippets` '
                                           'is `true`. Takes: "UNSPECIFIED" | "BRIEF" | "MEDIUM" | "DETAILED" | '
                                           '"MAX_ALLOWED".'},
 'list_shared_drives': {'pageSize': 'The maximum number of shared drives to return in each page.',
                        'pageToken': 'The page token to use for pagination.',
                        'query': 'The query to search for shared drives.'},
 'read_file_content': {'fileId': 'Required. The ID of the file to retrieve.',
                       'includeComments': 'Whether to include comments in the response. Set to true when the user '
                                          'asks about comments, feedback, action items, open questions, or '
                                          'discussion threads on the file, or before replying to or resolving a '
                                          'comment. Comments will be inlined in the text content of the file with '
                                          'a mapping to the comment threads. Note: Comments are only supported for '
                                          'Google Docs, Slides, and Sheets.'},
 'request_access': {'emailMessage': 'Optional. Optional message embedded in the request. This will appear in the '
                                    'email sent to the owner of the file.',
                    'fileId': 'Required. The ID of the file to request access to.',
                    'role': 'Required. The role to request. Supported roles (in descending order of access level): '
                            '* `writer` * `commenter` * `reader`'},
 'resolve_comment_thread': {'commentId': 'Required. The ID of the comment thread to work on.',
                            'fileId': 'Required. The ID of the file containing the comment thread.',
                            'operation': 'Required. The operation to perform on the comment thread. Takes: '
                                         '"OPERATION_UNSPECIFIED" | "RESOLVE" | "REOPEN".'},
 'search_files': {'excludeContentSnippets': 'If `true`, the content snippet will be excluded from the response. '
                                            'Must not be set to `true` if `snippetVerbosity` is specified.',
                  'includeExternalityState': 'Optional. When true, also returns `externality_state` for each file. '
                                             'Defaults to `false`.',
                  'includeRichMetadata': 'Optional. When true, also returns `owner_name`, '
                                         '`last_modifying_user_name`, `last_modifying_user_email`, `visibility`, '
                                         'and `last_commented_time`. Defaults to `false`.',
                  'orderBy': 'Optional. The sort order for the search results. Specifies a single sort clause with '
                             'syntax `<field> [asc|desc]`. Supported fields: - `modifiedTime` (defaults to `desc`) '
                             '- `viewedByMeTime` (defaults to `desc`) Examples: `modifiedTime desc`, '
                             '`viewedByMeTime`. If omitted or empty, results are ordered by relevance descending. '
                             'Unsupported fields or invalid directions return an error.',
                  'pageSize': 'The maximum number of files to return in each page.',
                  'pageToken': 'The page token to use for pagination.',
                  'query': 'The search query.',
                  'snippetVerbosity': 'Optional. Set to specify how verbose the snippets should be. Defaults to '
                                      '`DETAILED` if not set. Must not be set if `excludeContentSnippets` is '
                                      '`true`. Takes: "UNSPECIFIED" | "BRIEF" | "MEDIUM" | "DETAILED" | '
                                      '"MAX_ALLOWED".'},
 'share_file': {'chatSpaceId': 'Optional. The ID of the Chat space to share with, in the format `spaces/{space}`. '
                               'Exactly one of `emailAddress`, `chatSpaceId`, or `permissionId` must be provided.',
                'emailAddress': 'Optional. The email address of the user or group to share with. Exactly one of '
                                '`emailAddress`, `chatSpaceId`, or `permissionId` must be provided.',
                'expirationTime': 'Optional. The time at which this permission will expire. If not set, the '
                                  'permission does not expire. Expiration times have the following restrictions: * '
                                  'They can only be set on `user` and `group` permissions (including Chat spaces). '
                                  '* The time must be in the future. * The time cannot be more than a year in the '
                                  'future. * For folders, expiration time can only be set when `role` is `reader`. '
                                  '* Expiration time cannot be set on Shared Drive root folders.',
                'fileId': 'Required. The ID of the file, folder, or shared drive to share. Sharing a shared drive '
                          'adds the recipient as a member.',
                'permissionId': 'Optional. The permission ID to share with. Set to `"anyoneWithLink"` for public '
                                'link sharing. Exactly one of `emailAddress`, `chatSpaceId`, or `permissionId` '
                                'must be provided.',
                'role': 'Required. The role to grant. Supported roles (in descending order of access level): * '
                        '`organizer` (shared drives only) * `fileOrganizer` (shared drives and folders in shared '
                        'drives) * `writer` * `commenter` * `reader`'},
 'trash_file': {'fileId': 'Required. The ID of the file to trash.'},
 'update_file': {'description': 'Optional. The updated description of the file. If provided as an empty string, '
                                'clears the existing description.',
                 'downloadRestriction': 'Optional. Restrictions applied to downloading, printing, and copying the '
                                        "file. Only the file's owner (or an organizer in a shared drive) can "
                                        'modify download restrictions. Cannot be set on folders, Google Sites, or '
                                        'Google Forms. Takes: {"restrictedReader": boolean (Optional. Whether '
                                        'download, print, and copy are restricted for readers (viewers) and '
                                        'commenters.), "restrictedWriter": boolean (Optional. Whether download, '
                                        'print, and copy are restricted for writers (editors). If true, download, '
                                        'print, and copy are also restricted for readers and commenters.)}.',
                 'etag': 'Optional. Opaque version token used for optimistic concurrency control (preventing '
                         'concurrent edit conflicts). If set, the update fails with FAILED_PRECONDITION if the '
                         'file has been modified since the etag was returned. OMIT this field if you have not '
                         'previously retrieved the file. Never fabricate or manually format an etag value. ONLY '
                         'pass the exact, unaltered string previously received in `File.etag` or '
                         '`Revision.file_etag` from a prior read or write operation.',
                 'fileId': 'Required. The ID of the file to update.',
                 'folderColorRgb': 'The updated color of the folder, as an RGB hex string in the format `#RRGGBB` '
                                   '(e.g. `#4986e7`). Only applies to folders. The color is snapped to the nearest '
                                   "color in Drive's folder color palette.",
                 'inheritedPermissionsDisabled': 'Optional. Whether inherited permissions are disabled on the '
                                                 'folder. Set to true to disable inherited permissions '
                                                 '(restricting access to only users with direct permissions on the '
                                                 'folder), or false to re-enable inherited permissions. Only '
                                                 'supported for folders.',
                 'parentId': 'The updated parent id of the file. If the file has an existing parent, it will be '
                             'replaced, resulting in a folder move. If provided, must not be empty.',
                 'readOnly': 'Optional. Whether the content of the file is read-only. Setting this to true locks '
                             'the file to prevent edits, comments, suggestions, and title changes. Setting this to '
                             'false unlocks a previously locked file.',
                 'readOnlyReason': 'Optional. Optional reason for why the file was put into a read-only (locked) '
                                   'state. Can only be set when `readOnly` is set to true.',
                 'starred': 'Updates the starred state of the file.',
                 'title': 'The updated title of the file. If provided, must not be empty.',
                 'writersCanShare': "Optional. Whether users with only writer permission can modify the file's "
                                    'permissions and share the file.'},
 'upload_file_revision': {'base64Content': 'Optional base64-encoded binary content to upload. Either base64Content '
                                           'or textContent must be set, but not both.',
                          'contentMimeType': 'Required. The MIME type of the content to upload.',
                          'etag': 'Optional. Opaque version token used for optimistic concurrency control '
                                  '(preventing concurrent edit conflicts). If set, the upload fails with '
                                  'FAILED_PRECONDITION if the file has been modified since the etag was returned. '
                                  'OMIT this field if you have not previously retrieved the file. Never fabricate '
                                  'or manually format an etag value. ONLY pass the exact, unaltered string '
                                  'previously received in `File.etag` or `Revision.file_etag` from a prior read or '
                                  'write operation.',
                          'fileId': 'Required. The ID of the file to update with a new revision.',
                          'textContent': 'Optional UTF-8 text content to upload. Either base64Content or '
                                         'textContent must be set, but not both.'}}

DESCRIPTIONS = {'add_comment_reply': 'Call this tool to reply to a comment thread in a Google Drive file.',
 'copy_file': 'Call this tool to copy an existing File in Google Drive. The tool allows specifying a new title and '
              "a parent folder for the copy. If the title is not specified, the copy title will be 'Copy of "
              "{original title}'. If the parent folder is not specified, the copy will be created in the same "
              'folder as the original file, unless the requesting user does not have write access to that folder, '
              "in which case the copy will be created in the user's root folder. Pregenerated file IDs "
              '(`pregeneratedId`, obtained from `generate_ids`) are supported when copying non-Google Workspace '
              'files. Returns the newly created File object upon successful copying.',
 'create_file': 'Call this tool to create or upload a File to Google Drive. If uploading content, prefer '
                '`textContent` for text content. For non-UTF8 contents, use the `base64Content` field and base64 '
                'encode the data to set on that field. Returns a single File object upon successful creation. The '
                'following Google first-party mime types can be created without providing content: - '
                '`application/vnd.google-apps.document` - `application/vnd.google-apps.spreadsheet` - '
                '`application/vnd.google-apps.presentation` - `application/vnd.google-apps.form` (populate it with '
                'the Forms MCP `update_form` tool) Folders can be created by setting the mime type to '
                '`application/vnd.google-apps.folder`. When uploading content, the `contentMimeType` field is '
                'required and should match the type of the content being uploaded. By default, supported content '
                'will be converted to Google first-party mime types. To disable conversions for first-party mime '
                'types, set `disableConversionToGoogleType` to true. Pregenerated file IDs (`pregeneratedId`, '
                'obtained from `generate_ids`) are supported for non-Google Workspace files and folders '
                '(`application/vnd.google-apps.folder`). When uploading content with `pregeneratedId`, '
                '`disableConversionToGoogleType` must be set to true.',
 'download_file_content': 'Call this tool to download the content of a Drive file as a base64 encoded string. If '
                          'the file is a Google Drive first-party mime type, the `exportMimeType` field specifies '
                          'the desired export mime type. When the field is unset, defaults to plain text types '
                          '(e.g. `text/plain`, `text/csv`). If the file is not found, try using other tools like '
                          '`search_files` to find the file the user is requesting. If the user wants a natural '
                          'language representation of their Drive content, use the `read_file_content` tool '
                          '(`read_file_content` should be smaller and easier to parse).',
 'get_file_metadata': "Call this tool to find general metadata about a user's Drive file. Context window token "
                      'management can be tuned via `snippetVerbosity` (default is `SnippetVerbosity.DETAILED`) or '
                      'if only metadata is needed, use `excludeContentSnippets`. If the file is not found, try '
                      'using other tools like `search_files` to find the file the user is requesting.',
 'get_file_permissions': 'Call this tool to list the permissions of a Drive File.',
 'get_shared_drive_metadata': "Call this tool to find general metadata about a user's shared drive. If the shared "
                              'drive is not found, try using other tools like `list_shared_drives` to find the '
                              'shared drive the user is requesting.',
 'list_file_revisions': 'Call this tool to list the revisions of a Google Drive file. If the file is not found, '
                        'try using other tools like `search_files` to find the file the user is requesting.',
 'list_recent_files': 'Call this tool to find recent files for a user specified a sort order. Default sort order '
                      'is `recency` if orderBy is not set or set to an unsupported value. Context window token '
                      'management can be tuned via `snippetVerbosity` (default is `SnippetVerbosity.DETAILED`) or '
                      'if only metadata is needed, use `excludeContentSnippets`. Supported sort orders are: - '
                      "`recency`: The most recent timestamp from the file's date-time fields. - `lastModified`: "
                      'The last time the file was modified by anyone. - `lastModifiedByMe`: The last time the file '
                      'was modified by the user. The default page size is 10. Utilize `nextPageToken` to paginate '
                      'through the results.',
 'list_shared_drives': 'Search for shared drives using a structured query (syntax: `query_term operator values`). '
                       'Query terms & operators: - `name` (ops: contains, =, !=) — shared drive name Other '
                       'operators: `and`, `or`, `not`. Combine clauses with `and`, `or`, `not`, and parentheses. '
                       "String values must be single-quoted; escape embedded quotes as `\\'`. Examples: - `name "
                       "contains 'hello' and name contains 'goodbye'` Use `nextPageToken` to paginate. An empty "
                       'response means no more results.',
 'read_file_content': 'Call this tool to fetch a natural language representation of a known Drive file, and if '
                      'specified, its comments. REQUIREMENTS & WORKFLOW: - `fileId` is required. You MUST pass an '
                      'exact Drive file ID returned by a previous discovery tool (`search_files` or '
                      '`list_recent_files`) or provided explicitly in the user prompt. - If given a file title, '
                      'name, or topic without an explicit `fileId`, you MUST FIRST call `search_files` to find the '
                      'file and retrieve its `fileId` before invoking this tool. - Set `includeComments` to `true` '
                      'when the user asks about comments, feedback, action items, open questions, or discussion '
                      'threads on the file, or before replying to or resolving a comment. The file content may be '
                      "incomplete for very large files. The text representation will change over time, so don't "
                      'make assumptions about the particular format of the text returned by this tool. If '
                      'supported and specified, comment tags will be included in the content. Supported Mime '
                      'Types: - `application/vnd.google-apps.document` (supports comments) - '
                      '`application/vnd.google-apps.presentation` (supports comments) - '
                      '`application/vnd.google-apps.spreadsheet` (supports comments) - `application/pdf` - '
                      '`application/msword` - '
                      '`application/vnd.openxmlformats-officedocument.wordprocessingml.document` - '
                      '`application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` - '
                      '`application/vnd.openxmlformats-officedocument.presentationml.presentation` - '
                      '`application/vnd.oasis.opendocument.spreadsheet` - '
                      '`application/vnd.oasis.opendocument.presentation` - '
                      '`application/vnd.oasis.opendocument.text` - `image/png` - `image/jpeg` - `image/jpg` - '
                      '`text/*` - `video/*` (when a transcript is available) If the file is not found, try using '
                      'other tools like `search_files` to find the file the user is requesting using keywords.',
 'request_access': 'Call this tool to request access to a Google Drive file.',
 'resolve_comment_thread': 'Call this tool to resolve or re-open a comment thread in a Google Drive file.',
 'search_files': 'Search for Drive files using a structured query (syntax: `query_term operator values`). Only '
                 'terms in this list are supported. Combine clauses with `and`, `or`, `not`, and parentheses. '
                 "String values must be single-quoted; escape embedded quotes as `\\'`. Context window token "
                 'management can be tuned via `snippetVerbosity` (default is `SnippetVerbosity.DETAILED`) or if '
                 'only metadata is needed, use `excludeContentSnippets`. To display a folder hierarchy, directory '
                 'tree structure, or recursive directory and file counts, prefer `get_folder_tree` (when '
                 'available) over emulating tree traversal with `search_files`; use `search_files` first only if '
                 "you need to look up a named folder's ID. Use `title contains` instead of `title =` when "
                 'searching by file or folder name, unless the user explicitly asks for an exact full-title match. '
                 "Do NOT include document type terms (e.g., 'presentation', 'slides', 'deck', 'document', 'doc', "
                 "'spreadsheet', 'sheet', 'pdf', 'folder', 'project') inside `title` or `fullText` clauses. "
                 'Separate title keywords from file type terms and map them to `mimeType` clauses in the query. '
                 'Where a folder ID is expected (`parentId`, `ancestors`), `\'root\'` means the user\'s "My '
                 'Drive". Query terms & operators: - `title` (ops: contains, =, !=) — file title - `fullText` '
                 '(ops: contains) — title or body text - `mimeType` (ops: contains, =, !=) — MIME type - '
                 '`modifiedTime`, `viewedByMeTime`, `createdTime` (ops: `<=`, `<`, `=`, `!=`, `>`, `>=`). Use RFC '
                 '3339 UTC, e.g., `2012-06-04T12:00:00-08:00`. Date types not comparable. - `parentId` (ops: `=`, '
                 "`!=`). Direct children only. - `ancestors` (use `'<folderId>' in ancestors`). Files anywhere "
                 'under the folder, including nested subfolders. Recently moved files may take a short time to '
                 "appear. - `owner` (ops: `=`, `!=`). Use `'me'` for the requesting user. - `readers`, `writers` "
                 "(use `'me' in readers` or `'user@example.com' in writers`). - `creator` (ops: `=`, `!=`). `'me'` "
                 'or an email — who created the file. - `sharedFrom` (ops: `=`, `!=`). An email — who shared the '
                 'file with the user. - `sharedTo` (ops: `=`, `!=`). An email — who the user shared the file with. '
                 "- `visibility` (ops: `=`, `!=`): `'anyoneWithLink'`, `'anyoneCanFind'`, `'anyone'`, "
                 "`'domainWithLink'`, `'domainCanFind'`, `'domain'`, `'limited'` (not shared via link, domain or "
                 "publicly), `'external'` (shared with people outside the user's organization). - `sharedWithMe`, "
                 "`starred` (ops: `=`, `!=`). `true` or `false`. - `folderProperties` (use `'value' in "
                 "folderProperties`): `'syncedComputer'` (synced computer), `'syncFolder'` (synced folder). - "
                 "`followUp` (ops: `=`, `!=`): `'assignedcomments'` (aliases `'todos'`, `'actionitems'`), "
                 "`'suggestions'`, `'any'` — files with open follow-ups for the user. - `trashed` (ops: `=`, "
                 '`!=`). `true` or `false` (default `false`). Other operators: `and`, `or`, `not`, `in`. Examples: '
                 "- `title contains 'hello' and title contains 'goodbye'` - `modifiedTime > '2024-01-01T00:00:00Z' "
                 "and (mimeType contains 'image/' or mimeType contains 'video/')` - `mimeType = "
                 "'application/vnd.google-apps.project'` (for Drive projects) - `parentId = '1234567'` (direct "
                 "children of a folder) - `'1234567' in ancestors and mimeType = 'application/pdf'` (PDFs anywhere "
                 "under a folder) - `fullText contains 'hello'` - `owner = 'test@example.org'` - `sharedWithMe = "
                 "true` - `starred = true` - `owner = 'me'` (for files owned by the user) - "
                 "`'colleague@example.org' in writers and sharedFrom = 'colleague@example.org'` - `owner = 'me' "
                 "and visibility = 'anyone'` (user's files shared publicly or by link) - `'syncedComputer' in "
                 'folderProperties` Sorting (`orderBy` parameter, separate from `query`): single clause `<field> '
                 '[asc|desc]` (default: relevance desc). Unsupported fields or invalid directions return an error. '
                 'Supported fields: `modifiedTime`, `viewedByMeTime` (both default to `desc`). Examples: '
                 '`modifiedTime desc`, `viewedByMeTime`. Use `nextPageToken` to paginate. Duplicate results can '
                 'occur across page boundaries. An empty response means no more results.',
 'share_file': 'Call this tool to share a Google Drive file with a user, group, Google Chat space, or anyone with '
               'the link. Specify the recipient using `emailAddress` (for a user or group), `chatSpaceId` (for a '
               'Google Chat space), or `permissionId` (set to `"anyoneWithLink"` for public link sharing). When '
               'shared via `permissionId`, the response includes `shareableLink` to open the file. If the '
               'recipient already has permission to the file, this tool will update their permission level to '
               'match the role in this request only if the new role is higher than their current role, or update '
               'the expiration time if `expirationTime` is provided.',
 'trash_file': "Moves a Google Drive file to the user's trash. It does not permanently delete the file.Returns an "
               'empty response upon successful completion.',
 'update_file': 'Call this tool to update the metadata of, or lock/unlock, a Google Drive file. If the file is not '
                'found, try using other tools like `search_files` to find the file the user is attempting to '
                'update. For moving files, use `search_files` to identify the destination parent id. For folders, '
                '`folderColorRgb` changes the folder color. It must be an RGB hex string in the format `#RRGGBB` '
                "and is snapped to the nearest color in Drive's folder color palette.",
 'upload_file_revision': 'Call this tool to upload a new content revision for an existing blob file in Google '
                         'Drive. Prefer `textContent` for UTF-8 text content. For binary or non-UTF8 contents, use '
                         'the `base64Content` field and base64 encode the data. The `contentMimeType` field is '
                         'required and should match the type of the content being uploaded. If the file is not '
                         'found, try using other tools like `search_files` to find the file the user is attempting '
                         'to update.'}
