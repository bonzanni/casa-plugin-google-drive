"""Comment threads and open suggestions for the first part of read_doc."""
import json

from doc_model import Doc

THREADS_LIMIT = 12_000
TEXT_CUT = 300
CUT = " …(cut)"
RESOLVED_LEFT_OUT = "{count} resolved comment threads are not shown."
TEXTS_SHORTENED = ("The texts are cut short to fit; read_file_content with includeComments gives the comments"
                   " whole.")


def _suggested(value, inside=False):
    """IDs can be list entries or keys of change maps, anywhere under a suggested… key."""
    if isinstance(value, dict):
        for key, child in value.items():
            if inside:
                yield key
            yield from _suggested(child, inside or key.startswith("suggested"))
    elif isinstance(value, list):
        for child in value:
            yield from _suggested(child, inside)
    elif inside and isinstance(value, str):
        yield value


def _paragraphs(content, contents_start=None):
    """Each body paragraph with the start of its listing line, shared in a table of contents."""
    for item in content:
        start = item.get("startIndex", 0) if contents_start is None else contents_start
        if "paragraph" in item:
            yield start, item["paragraph"]
        elif "table" in item:
            for row in item["table"].get("tableRows", []):
                for cell in row.get("tableCells", []):
                    yield from _paragraphs(cell.get("content", []), contents_start)
        elif "tableOfContents" in item:
            yield from _paragraphs(item["tableOfContents"].get("content", []), start)


def _tabs(tabs):
    for tab in tabs:
        yield tab
        yield from _tabs(tab.get("childTabs", []))


def _lines(document, doc, suggestions):
    """The first ten distinct body lines per open suggestion, across all tabs."""
    found = {s["suggestionId"]: [] for s in suggestions}
    for tab in _tabs(document.get("tabs", [])):
        name = tab.get("tabProperties", {}).get("tabId", "")
        body = tab.get("documentTab", {}).get("body", {})
        starts = {}
        for start, paragraph in _paragraphs(body.get("content", [])):
            for key in _suggested(paragraph):
                if key in found:
                    starts.setdefault(key, set()).add(start)
        for key, positions in starts.items():
            for start in sorted(positions)[:10 - len(found[key])]:
                found[key].append(f"{name} {start}" if len(doc.tabs) > 1 else start)
    return found


def _author(post):
    author = post.get("author", {})
    return {"by": author.get("displayName"), "me": author.get("me"), "at": post.get("createTime")}


def _given(fields):
    return {key: value for key, value in fields.items() if value}


def _post(post):
    text = post.get("content", "")
    action = {"RESOLVE": "(resolved)", "REOPEN": "(reopened)"}.get(post.get("commentAction"))
    if action:
        text = f"{text} {action}" if text else action
    return _given({"postId": post["postId"], **_author(post), "text": text})


def _comment(thread):
    posts = [thread["headPost"], *thread.get("replies", [])]
    return _given({"commentId": thread["commentId"], "on": thread.get("plainTextQuote"),
                   "resolved": thread.get("status") == "RESOLVED", "posts": [_post(post) for post in posts]})


def _suggestion(thread, lines):
    return _given({"suggestionId": thread["suggestionId"], "what": thread.get("summaryText"),
                   **_author(thread.get("headPost", {})),
                   "replies": [_post(post) for post in thread.get("replies", [])], "lines": lines})


def _shorten(result, limit):
    """Shorten only the displayed texts, leaving names and IDs intact."""
    def cut(item, key):
        if len(item.get(key, "")) > limit:
            item[key] = item[key][:limit - len(CUT)] + CUT

    for comment in result["comments"]:
        cut(comment, "on")
        for post in comment["posts"]:
            cut(post, "text")
    for suggestion in result["suggestions"]:
        cut(suggestion, "what")
        for post in suggestion.get("replies", []):
            cut(post, "text")


def _size(result):
    return len(json.dumps(result, ensure_ascii=False))


def _fit(result):
    """Leave out resolved threads before shortening open ones. Even past the budget every open ID stays."""
    _shorten(result, TEXT_CUT)
    comments = result["comments"]
    count = 0
    while comments and comments[-1].get("resolved"):
        if _size(result) <= THREADS_LIMIT:
            return
        comments.pop()
        count += 1
        result["threads_note"] = RESOLVED_LEFT_OUT.format(count=count)
    if _size(result) <= THREADS_LIMIT:
        return
    result["threads_note"] = " ".join(filter(None, (result.get("threads_note"), TEXTS_SHORTENED)))
    for limit in (100, 30):
        _shorten(result, limit)
        if _size(result) <= THREADS_LIMIT:
            return
    for keep_text in (True, False):
        for kind, key, text in (("comments", "commentId", "on"), ("suggestions", "suggestionId", "what")):
            result[kind] = [_given({key: item[key], text: keep_text and item.get(text)}) for item in result[kind]]
        if _size(result) <= THREADS_LIMIT:
            return


def listed(answer: dict, doc: Doc) -> dict:
    """List comments and open suggestions for the whole document, even when only one tab is read."""
    document = answer["content"]
    comments = [_comment(thread) for thread in document.get("comments", [])]
    comments.sort(key=lambda thread: thread.get("resolved", False))
    suggestions = document.get("suggestions", [])
    pending = [s for s in suggestions if s.get("status") == "OPEN"]
    lines = _lines(document, doc, pending) if pending else {}
    result = {"comments": comments, "suggestions": [_suggestion(s, lines[s["suggestionId"]]) for s in pending],
              "settled": len(suggestions) - len(pending)}
    _fit(result)
    return result
