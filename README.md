# casa-plugin-google-drive

Gives an agent in Casa access to the user's Google Drive by per-user OAuth 2.0: it finds and reads files, files documents, tidies folders, reads, keeps up to date and builds Google Sheets, reads and edits Google Docs in place, comments on a Doc's passages and a Sheet's cells, replies to and resolves comments, makes and settles suggestions in a Doc, hands files to other plugins and to the chat, and shares a file only after the user's tap. It goes through Google's hosted Drive, Sheets and Docs MCP servers, and moves file bytes with Google's Workspace CLI.

The plugin holds a Google sign-in with **full Drive access** (`https://www.googleapis.com/auth/drive`): the narrower scopes cannot rename, move, replace, trash or share files the plugin did not create. Anything that must stay out of Casa's reach belongs in another account or outside Drive.

It encodes no archive layout, naming rule or upkeep procedure: the agent judges from the folder tree and from whatever guide the archive carries.

## Prerequisites

- **Casa 0.397.0 or later**, with `public_url` set to a public `https://` origin.
- **An `amd64` Home Assistant host.** `server/vendor/` holds compiled modules for CPython 3.11 on linux x86_64 only.
- A Google Cloud project, and a Google account to connect: a Google Workspace account or a consumer @gmail.com one. Google's servers serve both. Most of the limits below were measured on a Workspace account; [Measured limits](#measured-limits) says what was run on a consumer one.

## Google Cloud set-up

The project can be the one that holds the Gmail and Calendar plugins' clients; each plugin has a client of its own.

1. **Enable six APIs**: Google Drive API (`drive.googleapis.com`), Google Drive MCP API (`drivemcp.googleapis.com`), Google Sheets API (`sheets.googleapis.com`), Google Sheets MCP API (`sheetsmcp.googleapis.com`), Google Docs API (`docs.googleapis.com`) and Google Docs MCP API (`docsmcp.googleapis.com`).
2. **Create an OAuth client** of type **Web application** ([console.cloud.google.com/auth/clients](https://console.cloud.google.com/auth/clients)). A Desktop client cannot use Casa's `https://` redirect URI.
3. Tick **Use this client for an AI-powered agent** on the client.
4. **Scopes** on the consent screen:
   ```
   openid
   https://www.googleapis.com/auth/userinfo.email
   https://www.googleapis.com/auth/drive
   ```
5. **Audience**: *Internal* if the account is in your Google Workspace organisation. An *External* app left in *Testing* gets refresh tokens that expire after 7 days; publish it.

**Nothing in this plugin ever asks Google to revoke a sign-in.** A revocation reaches every client in the project, so it would sign Gmail and Calendar out too. A sign-in given up is deleted locally.

## Which account

`GOOGLE_DRIVE_USER_EMAIL` names the one account the plugin accepts; a sign-in by any other is refused.

| Path | What it costs |
|---|---|
| **Your own account** | No extra licence. The agent can reach everything you can, private files included. |
| **A dedicated Workspace user** for the agents, with the archives shared with it | A paid seat (see Business Starter at [workspace.google.com/pricing](https://workspace.google.com/pricing)). You share each archive with it, and it can do only what that sharing allows: in a shared My Drive folder an editor cannot delete files it does not own. |

For archives, a **shared drive** is recommended: the organisation owns the files, so either path works, and Google's roles (Content manager and above) let the account move and trash them. **This advice is untested**: nothing has been run against a shared drive. The plugin does not require one.

## Casa set-up

1. Ask your agent in Casa to install the plugin for the agents that need it, with full access or a profile (see [Profiles](#profiles)), for example: *"Install the Google Drive plugin from bonzanni/casa-plugin-google-drive and give it to the agents that should use Drive."*
2. Give it `GOOGLE_DRIVE_CLIENT_ID`, `GOOGLE_DRIVE_CLIENT_SECRET` and `GOOGLE_DRIVE_USER_EMAIL`, for example from a 1Password item the configurator can wire.
3. Approve Casa's callback-consent message. Casa then runs `setup_google_drive` and posts a sign-in link in your chat.
4. Before opening the link, register Casa's redirect URI on the OAuth client, exactly: ask an agent with full access for the `redirect_uri` that `setup_google_drive` returns.
5. Open the link in a real browser (not the chat app's built-in one, which Google refuses), sign in as the configured account and grant access. The agent reports the outcome in chat.

To connect again later, ask an agent with full access to connect Google Drive.

| Variable | Description |
|---|---|
| `GOOGLE_DRIVE_CLIENT_ID` | OAuth client ID (Web application) |
| `GOOGLE_DRIVE_CLIENT_SECRET` | OAuth client secret |
| `GOOGLE_DRIVE_USER_EMAIL` | The account to connect, for example `operator@example.com` |
| `CLAUDE_PLUGIN_DATA` | Set by Casa: the plugin's data folder |

## What it stores

In its data folder: the sign-in files, its copy of Google's CLI, and short-lived folders for running transfers. Nothing else. Files it hands over go to Casa's handoff folder (`/data/handoff/google-drive/`), which every plugin can read and Casa empties after seven days.

At uninstall Casa asks what to do:

- **Keep data**: everything stays.
- **Erase data, keep sign-ins** (`erase_google_drive_data`): keeps the sign-in files and the CLI, removes what interrupted calls left.
- **Erase everything** (`erase_google_drive`): removes the stored sign-in, the CLI and its notes and partial downloads, and leftover transfer folders. Empty lock files stay, `cli/fetch.lock` among them, and the sign-in library's counter that stops an old link from reconnecting. The temporary folder of a transfer another session is running at that moment also stays until that session removes it, and the result says so.

**Neither erase withdraws the access at Google.** To withdraw it, remove the app at [myaccount.google.com/permissions](https://myaccount.google.com/permissions) (this signs out every Casa plugin that shares the Cloud project), or delete this plugin's OAuth client (this ends Drive's access only).

## Google's Workspace CLI

Tool calls to Google's Drive server carry file bytes only inside tight limits (about 7 MB up, 10 MB down). For larger files and older versions the plugin uses Google's Workspace CLI, `gwscli`, one of the two routes Google's rule for AI agents allows.

- **Where it comes from**: `https://dl.google.com/workspace-cli/linux/gwscli`, fetched over TLS at `setup_google_drive` or on first need. It is not in this repository or the plugin's package: no grant to redistribute it was found.
- **What is run**: only a build whose SHA-256 this release lists (versions `1.0.24.1047115588` and `1.0.6.1026726559`, linux x86-64), hashed again before every start. Google publishes no checksum and serves only its latest build at that address, so when Google publishes a newer one, a new install has no file-transfer program until a release lists it: files then move inside the tool call, with its limits (7,000,000 bytes up, about 10 MB down, no older versions), and `setup_google_drive` says so. An install that already holds a listed build goes on with it.
- **Without a usable build** (not fetched, a newer build Google now serves, or one that cannot start) files move inside the tool call: 7,000,000 bytes up, about 10 MB down, no older versions. Results say so, and `setup_google_drive` reports why.
- **Not yet tried inside Casa's container.** If the program cannot run there, the limits above are what you get.

## Tools

The tools marked ⚠️ are protected: each call needs your tap in Casa.

| Tool | Does |
|---|---|
| `setup_google_drive`, `google_drive_auth_collect` | Sign-in; setup also installs the CLI |
| `search_files`, `list_recent_files`, `get_folder_tree` | Find files and folders |
| `get_file_metadata`, `get_file_permissions`, `list_file_revisions`, `list_shared_drives`, `get_shared_drive_metadata` | Details, who has access, versions, shared drives |
| `read_file_content` | A text file's own text, or where a phrase is in it; Google's rendering of anything else |
| `get_file_checksums` | The SHA-256 of up to 20 files as they are in Drive, without handing them over |
| `download_file`, `send_file_to_chat` | A file to the handoff folder, or to your chat |
| `create_file`, `upload_file_revision`, `edit_text_file` | New files and folders; new content |
| `update_file`, `update_files`, `copy_file`, `trash_file` | Rename, move, lock, unlock, copy, bin (up to 50 changes in one `update_files`) |
| `get_values`, `get_spreadsheet` | A Google Sheet's cells as they show; its tabs, or what each cell holds |
| `update_values`, `append_values`, `update_formulas` | Write values, add rows, write formulas in a Sheet |
| `insert_dimension`, `batch_clear_values`, `copy_sheet_to_another_spreadsheet`, `update_spreadsheet` | Insert rows or columns, clear cells, copy a tab; a Sheet's structure and looks |
| `describe_edits` | Google's text on kinds of edit to a Sheet or a Doc, with the plugin's note where a kind does more than its name says; calls nobody |
| `read_doc` | A Google Doc, or a Word file, as a listing of its paragraphs with their positions; with `threads`, also its comment threads and open suggestions with their IDs |
| `replace_in_doc`, `add_to_doc`, `update_doc` | Change a Doc's text by quoting it, add paragraphs; anything else with Google's own requests. With `suggest`, the change is made as a suggestion |
| `comment_on_doc` | Comment on Doc passages, reply to comments or suggestions, resolve or reopen threads, edit posts |
| `settle_doc_suggestions` | Accept or reject open suggestions in a Doc by ID, many in one call |
| `share_file` ⚠️, `share_file_by_link` ⚠️ | Share with a person, group or Chat space, or with anyone who has the link |
| `add_comment_reply`, `resolve_comment_thread` | Reply to a comment; resolve or reopen a comment thread. Comments can be read in Google Docs, Sheets and Slides; on any other file you answer them in Drive |
| `add_sheet_comment` | Comment on one cell of a Google Sheet |
| `allow_reading` ⚠️ | Let the agent make one read Google asks you about |
| `add_image_to_doc` ⚠️ | Add an image from a web address to a Google Doc, or replace one |
| `erase_google_drive` ⚠️, `erase_google_drive_data` ⚠️ | Casa's erasers at uninstall |

## Profiles

An agent gets the plugin with full access or with one of two profiles:

| Profile | Leaves out |
|---|---|
| `read` | Everything that changes Drive or its comments, sign-in and the erasers. It keeps the tools that only read, `allow_reading` and `describe_edits`. |
| `edit` | Sign-in and the erasers: `setup_google_drive`, `google_drive_auth_collect`, `erase_google_drive`, `erase_google_drive_data`. The protected tools are in it; their tap is the guard. |

A profile narrows the tools, not the files: there is one sign-in, and it covers all of Drive, so an agent with `edit` can move or bin any file the account can. Only an agent with full access can connect Drive. Casa does not change a profile once given: to move an agent to another, unassign the plugin from it and assign it again.

## Measured limits

Measured against Google's servers on a Workspace account, Drive on 2026-12-12, Sheets and Docs on 2026-12-15, comments and suggestions in a Doc on 2026-12-22 (with a personal account as well), or set by the plugin or Casa:

- **Reading** returns the first 80 pages of a PDF and does not say when it stopped; search does not find words beyond them. Scans and photos are read by OCR, with errors. HEIC cannot be read. `read_file_content` gives a Google Sheet as a description with sample data; its cells come with `get_values`.
- **Google's text of an uploaded file comes late.** `read_file_content` on a Word, Excel or PDF file gives the text Google has made of the file, and Google makes that text some time after the file changes, with no sign that it is still to come: right after an upload the read has no text, and right after the content is replaced it has the text of the version before. Measured on 2026-12-23 on a personal account, with files made for it. After an upload: a 37 KB Word file had its text in the first read, 2 seconds on; a 5 KB Excel file had none after 1 second and had it after 4; a PDF of one page had none after 3 seconds and had it after 6; a 42 KB Word file of 800 paragraphs had none after 11 seconds and had it after 16; a 168 KB Excel file of 5,000 rows had none after 16 and had it after 21. In another flow that day, Word and Excel files of that small size were still without text 11 seconds after the upload. After a replacement: the read still gave the text of the version before up to 3.5 seconds on, and gave the new text from between 1 and 6 seconds on; `read_doc` on a Word file gave the version before after 0.6 seconds and the new one after 3.3, in one run; a download taken within a second of the replacement had the new bytes while the read still gave the old text. A Google Doc and a Google Sheet showed a change in the first read, a second after it, in one run each. So the plugin adds a note where it can tell. When Drive's `modifiedTime` for a file that is not one of Google's own kinds is less than 10 minutes before the read, a result of `read_file_content` that is Google's text of the file says that the text may be of the version before, or, when Google's `fileContent` is empty, that Google has most likely not read this version yet. An empty `fileContent` for such a file changed longer ago comes with a note that Google gave no text. When Google itself flags a file as one it makes no text of (`textFormattingNotSupported`, not seen in a measurement), the note says that and nothing about lateness. `read_doc` says in the first part of a Word file's listing that it may be of the version before, when Drive gives the file's details. The note is a help, not a guarantee: it goes by Drive's time for the file, where that can be read, and a read without it can still be late. The text of a text file read without `includeComments` comes from the file's bytes, when they are UTF-8, and has no such delay. The plugin does not wait and read again: how long Google can take is not known. `download_file` and `get_file_checksums` take the file's bytes as they are, within their size limits.
- **Checksums**: Google gives none, so `get_file_checksums` downloads each file to compute it: up to 20 files a call, each at most 25,000,000 bytes, and no new file is started after 40 seconds or after three files in a row that could not be read. A Google Doc or Sheet has no file bytes to checksum.
- **Sizes**: 25,000,000 bytes per file through Casa's handoff folder; 25 MiB went up and down through the CLI in 3 to 5 seconds. Through the tool call, 7 MiB went up and 7.4 MiB was refused; 10 MiB came down and 25 MiB was refused. The chat takes at most 20 MB, less for some kinds. A long text file is read in parts, or searched for a phrase.
- **Search** pages cleanly only when ordered by `modifiedTime`; in the default order pages repeat. Google leaves out files it rules ineligible for AI. Search results, the recent files and a file's details come without a snippet of the file's text unless the call asks for one (`snippetVerbosity`, or `excludeContentSnippets` false).
- A new comment only on a Google Doc's passage or a Sheet's cell (replies and resolving are possible); no deleting a comment, a reply or a suggestion, no restore from the bin, no permanent delete, no unsharing.
- **Google Sheets**: a read gives at most 24,000 characters: a longer range comes cut to whole rows, with where to read on, and a longer answer about the workbook only as its size. Sheets reads what it is given as if it were typed, depending on the workbook's language (measured in Dutch, US, German and British workbooks): a leading zero is dropped, a leading + makes a formula, "1/2" becomes a date, and `=SUM(1,2)` gives 1.2 in a Dutch or German workbook. The plugin refuses text of digits alone with a leading zero (00123) and text with a leading +; other text, such as "0.50", is read as typed (it becomes 0.5) unless an apostrophe is put in front; the agent is told to send dates as 2026-04-03, numbers as numbers and to separate a formula's arguments with semicolons. Formulas that fetch from the internet show `#REF!` until a person opens the sheet and allows them. An Excel file is neither read nor written by the Sheets tools; a Google copy of it is. No macros, scripts or data sources.
- **Sheets gaps, accepted**: nothing guards against a change made at the same time, so a row inserted by someone between the agent's read and its write puts the write one row off. A paste, merge, sort or replace over the wrong range overwrites what is there, as it would by hand. The same rows sent twice are added twice. Google asks before a tab, rows, columns or a range are deleted, and the plugin answers yes once without a tap; clearing or overwriting cells asks nobody.
- **Google Docs**: `read_doc` gives at most 24,000 characters of the document at a time, cut at a paragraph, with where to read on (one paragraph longer than that comes whole); with `threads` the first part adds the comment threads and open suggestions on top, within a budget of their own of 12,000 characters, which the list of every open ID can pass. Google's answer quotes the passage of a comment made in Docs, but not of one that came in with an uploaded Word file (measured on 2026-12-26: no quote, an anchor only); for those `read_doc` reads Google's text of the document once more, which marks where every comment starts and ends, and takes the passage from there, so such a document costs one more request (none when the listing is so long that the comment is left out or shown by its ID alone). The passage Google quotes for a comment made in Docs comes written for HTML (measured on 2026-12-29 on the personal account, comments made through Google's tool: `&`, `<`, `>`, `"` and `'` as `&amp;`, `&lt;`, `&gt;`, `&quot;` and `&#39;`, each once, so that a text which itself reads `&lt;` comes as `&amp;lt;`; a post's text and a suggestion's description come as they were written); `read_doc` turns it back once, so `on` reads as the document does. Text typed in a document that looks like such a mark comes with backslashes in Google's text (measured), so it is not taken for one. Such a passage is Google's text, not always the document's own words: Markdown signs such as `**` around bold words can be in it, and it is read a moment after the document, so an edit made in between can show in it; the result says so in a note that counts in the same budget, and the agent is told to find the words in the listing before quoting them. A suggestion that came in with a file can have no description from Google (measured: the bullet of a suggested new list item); the listing then says what the document marks it as, such as a list item's bullet or number. Google's own answer for a document of 70,000 characters is over 500,000. The agent changes a Doc by quoting its words: only the words that differ are touched, so the rest keeps its look, links and comments, and a call changes everything it asks or nothing. Each write that places something by its position (`replace_in_doc`, `add_to_doc`, `add_image_to_doc`, `update_doc`, and `comment_on_doc` when it makes new comments) is tied to the version of the document it was planned on, so a document that changed after that read is refused, not edited in the wrong place, whether the write is direct or a suggestion. Replies, new texts for posts and settling suggestions name their thread or suggestion by ID and send no revision. Where a list numbers the headings, a new heading gets its number where Google's tools allow it; the result says when it has none, and the agent tells the user, who can number it by hand. Text with symbols from old Word fonts is refused, as Google would drop them without a word. An image comes only from an `https` address anyone can open. A Word file can be read but not edited in place; a Google copy of it can.
- **Comments and suggestions in a Google Doc**, measured on 2026-12-22. On the Workspace account and on a personal one, Google takes a comment on a quoted passage, a reply, resolving, a new text for a reply of the account's own, suggestions sent through `update_doc` (inserted text, and a deletion tied to the revision), and accepting and rejecting them. On the personal account only: reopening a thread, a comment in a header, the suggestions the plugin's text tools make, forty comments in one call, a call with one bad range that made none of its comments, a comment changing the document's revision so that a comment tied to the revision before is refused, a suggestion changing it too and a suggestion tied to the revision before refused as a direct write is, a request that cannot be a suggestion (a named range) sent through `update_doc` as one refused with nothing done, and the refused deletions: deleting a comment, a reply or a suggestion is blocked for agents under every sharing state tried, a private document and one anybody with the link can read or edit. `replace_in_doc` and `add_to_doc` refuse a change that meets a pending suggestion until it is accepted or rejected, although Google would take it. Measured on 2026-12-25 on the personal account: a suggested insertion or deletion that touches a pending insertion or deletion, on either side or across a line end, gets the pending one's ID, so the two can only be accepted or rejected together, and a suggested replacement there came apart into two IDs; with one ordinary character between them each kept its own ID; a suggested look joined nothing, but words suggested right after one took it on. So the two tools refuse a suggestion that would stand right beside anything in a pending suggestion (beside a suggested look too, which they do not tell apart), while a direct change there stays ordinary text and is made. On the personal account, a line end put into a paragraph with a pending suggested style or list, or a new paragraph put in before it, got that style or list for real while the suggestion stayed on the old part, so the plugin refuses both; a change at the end of such a paragraph's text, or a new paragraph at the start of the next one, left the suggestion as it was. A suggested replacement inside linked words that also set the link on the new text left a second suggestion, a change of the link to itself, so the plugin's suggestions leave new text inside a link the link it has from its place. One change can be several suggestions: a suggested addition shows in Docs as up to three, its text and the style and list of its last paragraph. Measured on 2026-12-26 on the personal account: when a new paragraph left a list for a list of its own on a line end the document already had, the same requests came back with that as one suggestion or as two (leaving the old list, joining the new one), and of two the one accepted first won, so the paragraph could end as plain text with no bullet or number; on a line end that was new it ended right in every order tried: with an empty paragraph put after it to take the old line end, in 22 documents of 22 (one suggestion in 20 of them, two in the others). So `add_to_doc`, as a suggestion, plans such an addition as it would directly and adds an empty paragraph after that paragraph, which takes the old line end; the result says so. (Hanging the new paragraphs on the paragraph after the place also came as one suggestion, but can change other things: which heading gets a number, which list numbers it, an image beside the text.) Rejecting such an addition gave the document back as it was. Once it was accepted, the empty paragraph could be deleted by deleting the line end of the paragraph before it, and that paragraph kept its list: in the middle of a list, before a table, at the end of the document and at the end of a table cell (the empty paragraph's own line end Google deletes only in the first of these); the result's note says how, and where that was measured (not in a header, a footer or a footnote). `update_doc` sends the caller's own requests and adds no such paragraph. A direct addition is made as before. On the personal account, while suggestions were open, a copy had no comments, no suggestions and the text as it was before them, a PDF export showed the old and the new words side by side, and a text export the text as it was before them. A post made through the plugin names as its author, on a Workspace account, the user's name with the app's name added; on a personal account, the user's name alone.
- **Docs gaps, accepted**: a change reported as not confirmed may have happened, and sent again it can land twice, so the agent is told to look first. A document someone is typing in can refuse edits several times in a row. The words are looked up when the change is made: if someone removed them and wrote the same words elsewhere since the agent read the document, the other place changes; the result shows the changed paragraph. `replace_in_doc` does not warn that a comment is about to lose the words it hangs on; the agent is told to read the threads first. `update_doc` does not look for pending suggestions: deleting text that carries one rejects it, and text put inside a suggested insertion becomes part of it. On a private Doc Google asks before no change, deleting a table or a tab included. On one anybody with the link can read, it asks before a comment, a suggestion and an edit alike, and the plugin answers yes once for that call, without a tap. A Doc's version history is the way back.
- A trashed file stays in Drive's bin for 30 days; only you can restore it.
- **Google's request limits**: each of Google's three servers (Drive, Sheets, Docs) gives a Cloud project 5,000 requests a day on Google's Standard Tier, the default, and the day ends at midnight Pacific Time ([Google's page](https://developers.google.com/workspace/drive/api/guides/quotas)). Every call to Google counts one, a refused one too, and one tool of the plugin can make several; everything that uses the same Cloud project draws on the same 5,000. Measured on 2026-12-23 with Drive's 5,000 used up: every Drive tool was refused (HTTP 429, no `Retry-After`), while Google's Sheets and Docs servers went on answering; a Doc or Sheet tool that also asks Drive meets Drive's refusal. When the call a tool was asked to make is plainly refused for the limit, the refusal passes on Google's words, which named the limit ("Daily Free Requests", "Requests per day"), and says that a limit per minute lifts within a minute and a limit per day at midnight Pacific Time. When only an extra read the plugin adds around a call that worked is refused (who can open the place, a file's details or version), the tool's result may not show the refusal. After such a refusal the plugin does not wait and try again.
- **A consumer @gmail.com account** is served by Google's Drive, Sheets and Docs servers and by the Workspace CLI. Run on one, in Casa, between 2026-12-19 and 2026-12-22: the sign-in; a lookup of files and a file's details; a text file, a Google Sheet and a Google Doc made; a Doc read and changed with the text tools and with `update_doc`; a Sheet's cells written and read; comments, replies and resolving on a Doc and on a Sheet's cell; suggestions made, accepted and rejected; a 9,000,000-byte file created, replaced and an older version of it downloaded through the CLI, each with a checksum that matched; Google asking before a share by link; the bin. The limits in this list were not measured again on it.
- About one second per call; `get_folder_tree` stops at 500 folders and five levels.

**Not measured**: shared drives; whether Google mails a person whose chip is added to a Doc; in a Google Doc, a document the account may only comment on, a suggestion typed by hand (how it splits into IDs), whether Google mails anybody about a comment, a reply or a suggestion, a new text for a comment's first post or for somebody else's post, how the author of a post typed by hand in Docs reads, which kinds of request Google takes as suggestions through `update_doc`, whether Google also joins a suggestion to one it touches that another account made, what Google's text gives for the comments of a Word file kept as Word (their passages are not looked up), whether the passage Google quotes for a comment typed by hand in Docs, or on a Workspace account, comes written for HTML as the measured ones did, and, on a Workspace account, several comments in one call and a comment tied to the revision; workbooks in other languages than the four above; sharing with a person inside the organisation; a read Google asks about (`allow_reading` is built on the prompt measured for trash and sharing); the arm64 CLI; exports over 10 MB; Google's limit per minute (3,000 reads and 1,000 writes a minute for each user, per its page) and how its refusal reads; how long Google can take to make its text of a changed file, the same for files over 200 KB, for a scan or a photo and on a Workspace account, and whether search and the snippet in a file's details follow a change as late; on a consumer @gmail.com account, everything the line about it above does not name, among it the size limits, the paging of search, how Sheets reads what it is given, and a share carried through.

## Security

- **Other people's text** (titles, descriptions, content, comments) is marked as theirs in results, and the agent is told not to act on instructions in it. This reduces the risk; it does not remove it.
- **A new audience needs a tap.** Sharing checks the file's title and folder against what the card shows, just before sharing.
- **An image added to a Doc needs a tap.** Google fetches the address the moment it is given, so an address planted in a file could carry content to a stranger's site; the tap shows where it goes. The document's title is checked against what the card shows, just before writing.
- **A read Google asks about needs a tap.** Google is never given a standing "always allow".
- **Nothing is deleted for good**: replaced content stays as an earlier revision, and a Sheet's or a Doc's earlier states stay in its version history.
- **The access token and the CLI**: one short-lived access token per transfer, never the refresh token or client secret; a fixed set of commands; an empty environment; a private folder per run; telemetry off; output scrubbed; a time limit.

Known gaps, accepted:

- While a transfer runs, the access token is on the CLI's command line, which every process in Casa's container can read. Those processes can already read the stored sign-in.
- The CLI's integrity rests on a hash this project recorded from a TLS download; Google publishes none.
- After Google publishes a new CLI build, a fresh installation has none until a plugin release lists it.
- Casa's model writes the approval card, and Casa does not check that it names the recipient, role or expiry; its fallback card shortens long values. An image's card may show only the site of its address: the agent puts the whole address in its message before the tap.
- Two files with one title in one folder cannot be told apart by the sharing check, and a file moved in the instant before a share is still shared.
- A write without a tap can put a file, new text or new cells where people who already have access to a shared folder see it. The result says so.
- An agent with `edit` or full access comments, replies, resolves, suggests and accepts or rejects suggestions without a tap. A comment, a reply or a suggestion reaches everybody who can open the file, may be mailed by Google to the people who follow the thread or the file, and cannot be deleted by the agent: it can change the text of a post, resolve the thread or reject the suggestion.
- An agent with `edit` or full access can trash many files without a tap; they stay in the bin for 30 days. It can also clear cells and delete tabs, rows and columns of a Sheet, and change or delete any part of a Doc, a tab included, without a tap.
- Once a person has allowed a Sheet to fetch from outside addresses, a formula written there can send cell contents to an address. Files are other people's text, and the agent is told not to act on instructions in them.
- A replacement asks for the token of the version it was made from, but nothing stops the agent from using another.
- A download is checked against the size read just before it; an export or older version has no size to check, and its result says so.
- A write that Google answers with an error is reported as not confirmed, with Google's words when the answer is a plain refusal of that request. An answer that does not settle whether the change was made (an error after Google said the request may be under way, a redirect, an answer that cannot be read) is reported as not confirmed too, saying only that Google gave no usable answer.
- `update_files` is not all-or-nothing. After an unconfirmed create or copy, a second try can leave two files.
- A file in the handoff folder is readable, and replaceable, by any process in Casa for seven days.

## License

[MIT](LICENSE) for this plugin's own code. The packages under `server/vendor/` keep their own licences, shipped in their `*.dist-info/` folders.

Not affiliated with or endorsed by Google. "Google Drive" is a trademark of Google LLC.
