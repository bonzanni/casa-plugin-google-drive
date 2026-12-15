"""Made Google Docs: a `read_doc` answer from a short description, its positions computed as Google counts them.

Google's rules, as recorded (raw 199, 201): positions are UTF-16 code units per segment, end excluded, and a
`startIndex` of 0 is left out. A body starts with a section break of one position; a header, footer or footnote
starts at 0. A paragraph's last text run ends in its line end. A table takes one position at its start, one at the
start of each row and of each cell, and one at its end. What Google left unmeasured follows the public
documents.get schema; a table of contents is counted like a table (one position before its content, one after),
which nothing recorded confirms.

    made(tab("t.0", "Tab 1", paragraph("Title", style="HEADING_1"), paragraph("A ", text("bold", bold=True))))

`numbered(answer)` computes the positions again, so a helper that changes a made answer's text can renumber it.
"""
import copy

NORMAL = "NORMAL_TEXT"
SIZES = {"NORMAL_TEXT": 11, "TITLE": 26, "SUBTITLE": 15, "HEADING_1": 20, "HEADING_2": 16, "HEADING_3": 14,
         "HEADING_4": 12, "HEADING_5": 11, "HEADING_6": 11}


# --- elements of a paragraph ---

def text(content, *, inserted="", deleted="", style_change=None, **style):
    """A text run. `inserted` / `deleted`: the ID of a pending suggestion it is in; `style_change`: a suggested
    text style, as a pending suggestion `s.style`."""
    run = {"content": content, "textStyle": style}
    if inserted:
        run["suggestedInsertionIds"] = [inserted]
    if deleted:
        run["suggestedDeletionIds"] = [deleted]
    if style_change is not None:
        run["suggestedTextStyleChanges"] = {"s.style": {"textStyle": style_change, "textStyleSuggestionState": {}}}
    return {"textRun": run}


def element(kind, *, length=1, inserted="", **properties):
    """Any element that is not text, such as `element("pageBreak")`; `length` is the positions it takes."""
    inner = {**properties, "textStyle": properties.get("textStyle", {})}
    if inserted:
        inner["suggestedInsertionIds"] = [inserted]
    return {kind: inner, "_length": length}


def person(name="", email="jo@example.com"):
    return element("person", personId="kix.person", personProperties={**({"name": name} if name else {}),
                                                                     "email": email})


def rich_link(title, uri="https://docs.google.com/document/d/1other"):
    return element("richLink", richLinkId="kix.link", richLinkProperties={"title": title, "uri": uri})


def date(display):
    return element("dateElement", dateId="kix.date", dateElementProperties={"displayText": display})


def image(object_id):
    return element("inlineObjectElement", inlineObjectId=object_id)


def footnote(footnote_id, number):
    return element("footnoteReference", footnoteId=footnote_id, footnoteNumber=str(number))


# --- structural elements ---

def paragraph(*parts, style=NORMAL, list_id="", level=0, positioned=(), **paragraph_style):
    """A paragraph of `parts` (a str is a text run without a look), its line end added: to the last part when it is
    a text run in no suggestion, else as a run of its own. A last part that is a text run ending in a line end is
    taken as the paragraph's line end."""
    elements = [text(part) if isinstance(part, str) else copy.deepcopy(part) for part in parts]
    last = elements[-1]["textRun"] if elements and "textRun" in elements[-1] else None
    if last is None or not last["content"].endswith("\n"):
        if last is not None and not any(key.startswith("suggested") for key in last):
            last["content"] += "\n"
        else:
            elements.append(text("\n"))
    made = {"elements": elements, "paragraphStyle": {"namedStyleType": style, **paragraph_style}}
    if list_id:
        made["bullet"] = {"listId": list_id, "textStyle": {}, **({"nestingLevel": level} if level else {})}
    if positioned:
        made["positionedObjectIds"] = list(positioned)
    return {"paragraph": made}


def section_break():
    return {"sectionBreak": {"sectionStyle": {"sectionType": "CONTINUOUS"}}}


def contents(*paragraphs):
    """A table of contents made of these paragraphs."""
    return {"tableOfContents": {"content": [as_content(item) for item in paragraphs]}}


def cell(*content, rows=1, columns=1):
    """A table cell; a str is a paragraph of that text. `rows` / `columns`: how far it spans."""
    return {"content": [as_content(item) for item in content] or [paragraph("")],
            "tableCellStyle": {"rowSpan": rows, "columnSpan": columns}}


def table(*rows):
    """A table of rows, each a list of cells; anything that is not a `cell` is the content of one (a str a paragraph
    of that text)."""
    def as_cell(item):
        return item if isinstance(item, dict) and "tableCellStyle" in item else cell(item)

    made_rows = [{"tableCells": [as_cell(item) for item in row]} for row in rows]
    return {"table": {"rows": len(rows), "columns": max(len(row) for row in rows), "tableRows": made_rows}}


def as_content(item):
    return paragraph(item) if isinstance(item, str) else item


# --- lists ---

def bullets(symbols="●"):
    """A bulleted list; its levels take `symbols` in turn. Google's BULLET_DISC_CIRCLE_SQUARE is "●○■"."""
    return {"listProperties": {"nestingLevels": [{"glyphSymbol": symbols[level % len(symbols)],
                                                  "glyphFormat": f"%{level}"} for level in range(9)]}}


def numbers():
    """Google's NUMBERED_DECIMAL_ALPHA_ROMAN: 1., a., i., and so on."""
    kinds = ("DECIMAL", "ALPHA", "ROMAN")
    return {"listProperties": {"nestingLevels": [{"glyphType": kinds[level % 3], "glyphFormat": f"%{level}."}
                                                 for level in range(9)]}}


def nested():
    """Google's NUMBERED_DECIMAL_NESTED: 1., 1.1., 1.1.1., and so on."""
    return {"listProperties": {"nestingLevels": [
        {"glyphType": "DECIMAL", "glyphFormat": "".join(f"%{each}." for each in range(level + 1))}
        for level in range(9)]}}


def checks():
    """A checklist, Google's BULLET_CHECKBOX: neither a symbol nor a numbering glyph (206)."""
    return {"listProperties": {"nestingLevels": [{"glyphType": "GLYPH_TYPE_UNSPECIFIED", "glyphFormat": f"%{level}"}
                                                 for level in range(9)]}}


# --- tabs and the answer ---

def tab(tab_id, title, *body, headers=None, footers=None, footnotes=None, lists=None, children=()):
    """A tab. `body`: its structural elements after the first section break (a str is a paragraph). `headers`,
    `footers`, `footnotes`: ID to a list of structural elements. Its images are those its paragraphs name."""
    def segments(found, key):
        return {sid: {key: sid, "content": [as_content(item) for item in items]}
                for sid, items in (found or {}).items()}

    document = {
        "body": {"content": [section_break(), *(as_content(item) for item in body)]},
        "headers": segments(headers, "headerId"),
        "footers": segments(footers, "footerId"),
        "footnotes": segments(footnotes, "footnoteId"),
        "lists": copy.deepcopy(lists or {}),
        "namedStyles": {"styles": [
            {"namedStyleType": name, "textStyle": {"fontSize": {"magnitude": size, "unit": "PT"}},
             "paragraphStyle": {"namedStyleType": name, "spaceBelow": {"unit": "PT"}}}
            for name, size in SIZES.items()]},
    }
    for kind, properties in (("inlineObjects", "inlineObjectProperties"),
                             ("positionedObjects", "positionedObjectProperties")):
        found = _image_ids(document, kind)
        if found:
            document[kind] = {object_id: {"objectId": object_id, properties: {"embeddedObject": {
                "imageProperties": {"contentUri": f"https://docs.example/{object_id}"}}}} for object_id in found}
    made = {"tabProperties": {"tabId": tab_id, "title": title}, "documentTab": document}
    if children:
        made["childTabs"] = list(children)
    return made


def made(*tabs, title="Made", revision="rev-1", document_id="1doc"):
    """The answer of Google's `read_doc` for a document of these tabs, positions computed."""
    content = {"documentId": document_id, "revisionId": revision, "title": title,
               "suggestionsViewMode": "SUGGESTIONS_INLINE", "tabs": copy.deepcopy(list(tabs))}
    _number_tabs(content["tabs"], 0)
    return numbered({"content": content})


def numbered(answer):
    """`answer` with every position computed again from its text (in place, and returned)."""
    for each in _all_tabs(answer["content"]["tabs"]):
        document = each["documentTab"]
        _place(document["body"]["content"], 0)
        for kind in ("headers", "footers", "footnotes"):
            for segment in document.get(kind, {}).values():
                _place(segment["content"], 0)
    return answer


def length(content: str) -> int:
    """The UTF-16 length of a text, as Google counts positions."""
    return sum(2 if ord(character) > 0xFFFF else 1 for character in content)


def _place(content, at):
    for item in content:
        _set(item, at)
        if "paragraph" in item:
            for part in item["paragraph"]["elements"]:
                if "textRun" in part:
                    size = length(part["textRun"]["content"])
                else:                   # its length as made, or as numbered before
                    size = part.pop("_length", None) or part["endIndex"] - part.get("startIndex", 0)
                _set(part, at)
                at += size
                part["endIndex"] = at
        elif "table" in item:
            at += 1
            for row in item["table"]["tableRows"]:
                _set(row, at)
                at += 1
                for each in row["tableCells"]:
                    _set(each, at)
                    at = _place(each["content"], at + 1)
                    each["endIndex"] = at
                row["endIndex"] = at
            at += 1
        elif "tableOfContents" in item:
            at = _place(item["tableOfContents"]["content"], at + 1) + 1
        else:                           # a section break
            at += 1
        item["endIndex"] = at
    return at


def _set(item, at):
    item.pop("startIndex", None)
    if at:
        item["startIndex"] = at


def _number_tabs(tabs, level, parent=""):
    for index, each in enumerate(tabs):
        each["tabProperties"]["index"] = index
        if level:
            each["tabProperties"]["nestingLevel"] = level
            each["tabProperties"]["parentTabId"] = parent
        _number_tabs(each.get("childTabs", []), level + 1, each["tabProperties"]["tabId"])


def _all_tabs(tabs):
    for each in tabs:
        yield each
        yield from _all_tabs(each.get("childTabs", []))


def _image_ids(value, kind):
    """The IDs of the inline images (`kind` "inlineObjects") or positioned ones ("positionedObjects") named in it."""
    if isinstance(value, dict):
        if kind == "inlineObjects":
            found = [value["inlineObjectElement"]["inlineObjectId"]] if "inlineObjectElement" in value else []
        else:
            found = list(value.get("positionedObjectIds", []))
        return found + [object_id for item in value.values() for object_id in _image_ids(item, kind)]
    if isinstance(value, list):
        return [object_id for item in value for object_id in _image_ids(item, kind)]
    return []
