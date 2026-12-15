"""Google's `batchUpdate` on a made or recorded `read_doc` answer: a small model of the rules that were measured.

    after = applied(answer, plan.requests)      # a new answer, positions computed again; `answer` stays as it was

The requests act one after the other, each on the positions the one before it left. What was measured (the live checks'
numbers): inserted text has the look of what stands before it (182), at a paragraph's start of what stands after; a line
end in it makes a paragraph, and both halves keep the paragraph's style and its list (180, 186), at the start of a
heading in a list too, whatever stands before it (281); a heading's ID stays with the words it had (272, 274, 281), and
the one Google makes up for a new heading is left out here; a deletion can take whole paragraphs (190), never a line end
Google holds to be needed (138, 197); `fields` names what is set, and what is named there and absent from the style is
cleared (184, 188); no link to a bookmark can be set (354, 365), but text put inside linked words takes their link,
whichever it is (361, 363), and a style that does not name `link` leaves it (367); bullets come off with their list
spacing (188) and go on as a new list with the indent of its level, whatever the indent was, on empty paragraphs too
(206, 210); they join the list of the paragraph right before them when that is of the same preset, a heading's list too
(320), and not when it is of another (322, 324); leading tabs make the level and go (206); an image is one position in
its paragraph (192).

What nobody measured raises `Unmeasured` instead of guessing: what link text gets at the edge of linked words, unless
the requests go on to set it; a deletion that would join two paragraphs, text put
between two characters in a suggestion, a deletion inside one, bullets put on an item of a list. Also not modelled: a
style over a whole line can take in its line end (172)."""
import copy
import json

from docs_made import bullets, checks, nested, numbered, numbers

# The line end Google refuses to delete, in its own words (138, 197).
REFUSED = "Invalid deletion range. Cannot delete the requested range."
NO_BOOKMARK = "Cannot link to an invalid bookmark ID."           # and to set any link to a bookmark (354)
_EDGE = {"url": "the link of text put at the edge of linked words: not measured"}
_PRESETS = {"BULLET_DISC_CIRCLE_SQUARE": bullets("●○■"), "NUMBERED_DECIMAL_ALPHA_ROMAN": numbers(),
            "NUMBERED_DECIMAL_NESTED": nested(), "BULLET_CHECKBOX": checks()}
_NEEDS_LINE_END = ("table", "sectionBreak", "tableOfContents")


class Refused(Exception):
    """Google refuses the request."""


class Unmeasured(Exception):
    """Nobody measured what Google does with this."""


def applied(answer: dict, requests: list) -> dict:
    """`answer` after these requests."""
    answer = copy.deepcopy(answer)
    for request in requests:
        ((kind, inner),) = request.items()
        _KINDS[kind](answer, copy.deepcopy(inner))
        numbered(answer)
    if json.dumps(_EDGE) in json.dumps(answer):
        raise Unmeasured("the link of text put at the edge of linked words")
    return answer


# --- where a position is ---

def _document(answer, where):
    def walk(tabs):
        for each in tabs:
            if each["tabProperties"]["tabId"] == where["tabId"]:
                return each["documentTab"]
            found = walk(each.get("childTabs", []))
            if found:
                return found
        return None

    document = walk(answer["content"]["tabs"])
    if document is None:
        raise Refused(f"no tab {where['tabId']}")
    return document


def _contents(content):
    """Every list of structural elements in this one, itself first: a table's cells have their own."""
    yield content
    for item in content:
        for row in item.get("table", {}).get("tableRows", []):
            for cell in row["tableCells"]:
                yield from _contents(cell["content"])


def _paragraphs(answer, where):
    """(list of structural elements, index in it) of every paragraph of the tab's segment `where` names."""
    document = _document(answer, where)
    segment = where.get("segmentId", "")
    if segment:
        (content,) = [document[kind][segment]["content"] for kind in ("headers", "footers", "footnotes")
                      if segment in document.get(kind, {})]
    else:
        content = document["body"]["content"]
    return [(each, at) for each in _contents(content) for at, item in enumerate(each) if "paragraph" in item]


def _touched(answer, span):
    """The paragraphs a range touches."""
    start, end = span.get("startIndex", 0), span["endIndex"]
    if start >= end:
        raise Refused("The range should not be empty.")
    return [(content, at) for content, at in _paragraphs(answer, span)
            if content[at].get("startIndex", 0) < end and start < content[at]["endIndex"]]


# --- a paragraph as its characters ---

def _opened(paragraph):
    """A paragraph's characters and other elements, one by one, the line end last: each as an element of its own."""
    opened = []
    for element in paragraph["elements"]:
        if "textRun" in element:
            opened += [{"textRun": {**copy.deepcopy(element["textRun"]), "content": character}}
                       for character in element["textRun"]["content"]]
        else:
            opened.append(element)
    return opened


def _closed(opened):
    """The elements again: neighbouring characters that are alike in all but their text make one run."""
    elements = []
    for each in opened:
        last = elements[-1].get("textRun") if elements else None
        if "textRun" in each and last and _alike(last, each["textRun"]):
            last["content"] += each["textRun"]["content"]
        else:
            elements.append(copy.deepcopy(each))
    return elements


def _alike(one, other):
    return {**one, "content": ""} == {**other, "content": ""}


def _size(element):
    if "textRun" in element:
        return 2 if ord(element["textRun"]["content"]) > 0xFFFF else 1
    return element.get("_length") or element["endIndex"] - element.get("startIndex", 0)


def _inner(element):
    """What an element holds: the dict with its `textStyle` and its suggestions."""
    return next(value for key, value in element.items() if key not in ("startIndex", "endIndex", "_length"))


def _offset(item, opened, position):
    """The index in `opened` of the character that starts at `position`."""
    at = item.get("startIndex", 0)
    for index, element in enumerate(opened):
        if at == position:
            return index
        at += _size(element)
    if at == position:
        return len(opened)
    raise Refused(f"{position} is inside a character")


def _suggestions(element):
    return {key: value for key, value in _inner(element).items() if key.startswith("suggested") and value}


# --- the requests ---

def _insert(answer, location, new):
    """Puts the elements `new(look)` at a location, `look` being what Google gives text there; a line end among them
    splits the paragraph."""
    position = location["index"]
    for content, at in _paragraphs(answer, location):
        item = content[at]
        if item.get("startIndex", 0) <= position < item["endIndex"]:
            break
    else:
        raise Refused("The insertion index must be inside the bounds of an existing paragraph.")
    paragraph = item["paragraph"]
    opened = _opened(paragraph)
    index = _offset(item, opened, position)
    if index and _suggestions(opened[index - 1]) and _suggestions(opened[index - 1]) == _suggestions(opened[index]):
        raise Unmeasured("text put inside a suggestion")
    look = _inner(opened[index - 1] if index else opened[0]).get("textStyle", {})
    links = [_inner(each).get("textStyle", {}).get("link") for each in opened[max(index - 1, 0):index + 1]]
    put = new(look)
    if links != links[:1] * 2 and any(links):
        for element in put:
            if element.get("textRun", {}).get("content") != "\n":
                _inner(element)["textStyle"]["link"] = _EDGE
    opened[index:index] = put
    halves, line = [], []
    for element in opened:
        line.append(element)
        if element.get("textRun", {}).get("content") == "\n":
            halves.append(line)
            line = []
    content[at:at + 1] = [{"paragraph": {**copy.deepcopy(paragraph), "elements": _closed(half)}} for half in halves]
    for later in content[at + 1:at + len(halves)]:
        later["paragraph"].pop("positionedObjectIds", None)
    for half in content[at + (index > 0):at + len(halves) - (index == 0)]:
        half["paragraph"]["paragraphStyle"].pop("headingId", None)


def _insert_text(answer, request):
    if not request["text"]:
        raise Refused("The text to insert is empty.")
    _insert(answer, request["location"], lambda look: [
        {"textRun": {"content": character, "textStyle": dict(look)}} for character in request["text"]])


def _insert_image(answer, request):
    objects = _document(answer, request["location"]).setdefault("inlineObjects", {})
    object_id = f"kix.image-{len(objects) + 1}"
    _insert(answer, request["location"], lambda look: [
        {"inlineObjectElement": {"inlineObjectId": object_id, "textStyle": dict(look)}, "_length": 1}])
    objects[object_id] = {"objectId": object_id, "inlineObjectProperties": {"embeddedObject": {
        "imageProperties": {"sourceUri": request["uri"]}, "size": request.get("objectSize", {})}}}


def _delete(answer, request):
    span = request["range"]
    start, end = span.get("startIndex", 0), span["endIndex"]
    touched = _touched(answer, span)
    if sum(min(end, content[at]["endIndex"]) - max(start, content[at].get("startIndex", 0))
           for content, at in touched) != end - start:
        raise Unmeasured("a deletion of more than the text of paragraphs")
    for content, at in reversed(touched):
        item = content[at]
        opened = _opened(item["paragraph"])
        first = _offset(item, opened, max(start, item.get("startIndex", 0)))
        last = _offset(item, opened, min(end, item["endIndex"]))
        if any(_suggestions(element) for element in opened[first:last]):
            raise Unmeasured("a deletion inside a suggestion")
        if last < len(opened):
            if len(touched) > 1:
                raise Unmeasured("a deletion that joins two paragraphs")
            del opened[first:last]
            item["paragraph"]["elements"] = _closed(opened)
            continue
        if at + 1 == len(content) or any(key in content[at + 1] for key in _NEEDS_LINE_END):
            raise Refused(REFUSED)
        if first:
            raise Unmeasured("a deletion that joins two paragraphs")
        del content[at]


def _set_fields(style, given, fields):
    """Sets what `fields` names: to what `given` has, and cleared where it has nothing."""
    for field in fields.split(","):
        if field in given:
            style[field] = copy.deepcopy(given[field])
        else:
            style.pop(field, None)


def _text_style(answer, request):
    span = request["range"]
    if any(key.startswith("bookmark") for key in request["textStyle"].get("link", {})):
        raise Refused(NO_BOOKMARK)
    for content, at in _touched(answer, span):
        item = content[at]
        opened = _opened(item["paragraph"])
        first = _offset(item, opened, max(span.get("startIndex", 0), item.get("startIndex", 0)))
        last = _offset(item, opened, min(span["endIndex"], item["endIndex"]))
        for element in opened[first:last]:
            _set_fields(_inner(element).setdefault("textStyle", {}), request["textStyle"], request["fields"])
        item["paragraph"]["elements"] = _closed(opened)


def _paragraph_style(answer, request):
    for content, at in _touched(answer, request["range"]):
        _set_fields(content[at]["paragraph"]["paragraphStyle"], request["paragraphStyle"], request["fields"])


def _bullets_on(answer, request):
    lists = _document(answer, request["range"]).setdefault("lists", {})
    touched, preset = _touched(answer, request["range"]), _PRESETS[request["bulletPreset"]]
    content, at = touched[0]
    list_id = content[at - 1].get("paragraph", {}).get("bullet", {}).get("listId") if at else None
    if list_id is None or _glyphs(lists[list_id]) != _glyphs(preset):
        list_id = f"kix.list-{len(lists) + 1}"
        lists[list_id] = copy.deepcopy(preset)
    for content, at in touched:
        paragraph = content[at]["paragraph"]
        if "bullet" in paragraph:
            raise Unmeasured("bullets on an item of a list")
        opened, level = _opened(paragraph), 0
        while opened[level].get("textRun", {}).get("content") == "\t":
            level += 1
        paragraph["elements"] = _closed(opened[level:])
        paragraph["bullet"] = {"listId": list_id, "textStyle": {}, **({"nestingLevel": level} if level else {})}
        paragraph["paragraphStyle"].update(indentFirstLine={"magnitude": 18 + 36 * level, "unit": "PT"},
                                           indentStart={"magnitude": 36 + 36 * level, "unit": "PT"})


def _glyphs(a_list):
    return [(level.get("glyphSymbol"), level.get("glyphType")) for level in a_list["listProperties"]["nestingLevels"]]


def _bullets_off(answer, request):
    for content, at in _touched(answer, request["range"]):
        content[at]["paragraph"].pop("bullet", None)
        content[at]["paragraph"]["paragraphStyle"].pop("spacingMode", None)


_KINDS = {"insertText": _insert_text, "deleteContentRange": _delete, "updateTextStyle": _text_style,
          "updateParagraphStyle": _paragraph_style, "createParagraphBullets": _bullets_on,
          "deleteParagraphBullets": _bullets_off, "insertInlineImage": _insert_image}
