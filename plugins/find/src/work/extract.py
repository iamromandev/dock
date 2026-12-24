"""The child process: reads the untrusted file on standard input and writes one JSON line on standard output,
{"pages": [...]} for a PDF, {"sections": [[heading, text], ...]} for a Word file, or {"error": code}. Run as
`extract.py <kind> <most characters of text>`; it imports nothing of the plugin's. Nothing of the file goes
into an error."""

import json
import os
import resource
import sys
import zipfile
from xml.parsers import expat

MEMORY = 1 << 30  # bytes of address space
XML_LIMIT = 200_000_000  # bytes of XML a Word file may expand to
SECTION_COST = 50  # characters one Word paragraph counts besides its own: millions of tiny ones cost memory too
OFFICE = b"\xd0\xcf\x11\xe0"  # how an encrypted Word file starts: it is no zip
WORD = ("http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "http://purl.oclc.org/ooxml/wordprocessingml/main")  # the second: "Strict Open XML"
FALLBACK = "http://schemas.openxmlformats.org/markup-compatibility/2006 Fallback"  # a second copy of a text box
# pPrChange: the style a paragraph had before a tracked change; moveFrom: where moved text was;
# del: text a tracked change deleted
SKIPPED = ("Fallback", "pPrChange", "moveFrom", "del")


class Refused(Exception):
    """The file is not read; the message is the error code."""


def limit_memory():
    if sys.platform == "linux":  # macOS refuses to set it
        hard = resource.getrlimit(resource.RLIMIT_AS)[1]
        most = MEMORY if hard == resource.RLIM_INFINITY else min(MEMORY, hard)
        resource.setrlimit(resource.RLIMIT_AS, (most, most))


def pdf(file, limit):
    """The text of each page."""
    import pypdfium2
    import pypdfium2.raw

    try:
        document = pypdfium2.PdfDocument(file)
    except pypdfium2.PdfiumError as e:
        raise Refused("password" if e.err_code == pypdfium2.raw.FPDF_ERR_PASSWORD else "damaged") from None
    texts, total = [], 0
    for index in range(len(document)):
        page = document[index]
        textpage = page.get_textpage()
        total += textpage.count_chars() + 1  # the 1: endless empty pages reach the limit too
        if total > limit:
            raise Refused("text")
        text = textpage.get_text_range(errors="replace").replace("\r\n", "\n")
        texts.append(text.replace("\ufffe", ""))  # PDFium's mark for a word hyphenated at a line end
        textpage.close()
        page.close()
    return {"pages": texts}


def _tag(name):
    """The local name of a Word element, "Fallback" for the repeated one, else ""."""
    uri, _, tag = name.rpartition(" ")
    return tag if uri in WORD else "Fallback" if name == FALLBACK else ""


def _value(attributes, name):
    return next((attributes[key] for uri in WORD if (key := f"{uri} {name}") in attributes), "")


def _is_outline(level):
    return level.isdigit() and int(level) < 9  # 9 is "body text"


def _refuse_doctype(*_):
    raise Refused("damaged")  # Word writes none; without one there are no entities to expand or fetch


def _parse(archive, name, room, start, end=None, text=None):
    """Feeds one XML part of the archive to the handlers, in blocks. Returns `room` less the bytes it expanded to,
    whatever the zip header claims."""
    info = archive.getinfo(name)
    if info.flag_bits & 1:
        raise Refused("password")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise Refused("damaged")  # zipfile does not bound what the other methods expand at once
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _refuse_doctype
    parser.StartElementHandler = start
    if end:
        parser.EndElementHandler = end
    if text:
        parser.CharacterDataHandler = text
    with archive.open(info) as part:
        while block := part.read(1 << 16):
            room -= len(block)
            if room < 0:
                raise Refused("text")
            parser.Parse(block, False)
    parser.Parse(b"", True)
    return room


def _heading_styles(archive, room):
    """The ids of the styles that make a paragraph a heading, and `room` as _parse leaves it."""
    found, style = set(), [""]

    def start(name, attributes):
        tag = _tag(name)
        if tag == "style":
            style[0] = _value(attributes, "styleId")
        elif tag == "name":
            called = _value(attributes, "val").lower()
            if called.startswith("heading") or called == "title":
                found.add(style[0])
        elif tag == "outlineLvl" and _is_outline(_value(attributes, "val")):
            found.add(style[0])

    if "word/styles.xml" in archive.namelist():
        room = _parse(archive, "word/styles.xml", room, start)
    return found, room


class _Body:
    """The paragraphs of document.xml, in order, each under the heading above it. Table cells are just paragraphs."""

    def __init__(self, headings, limit):
        self.headings, self.limit = headings, limit
        self.sections, self.title, self.total = [], "", 0
        self.has_text = False  # whether text came under the title
        self.open = []  # the tags above the parser
        self.paragraphs = []  # [pieces, is a heading]; a text box nests one paragraph in another
        self.skipping = 0

    def empty_heading(self):
        """Keeps the heading above if no text came under it: its words are then all that can be found."""
        if self.title and not self.has_text:
            self.add(len(self.title) + SECTION_COST)
            self.sections.append([self.title, ""])

    def add(self, size):
        self.total += size
        if self.total > self.limit:
            raise Refused("text")

    def start(self, name, attributes):
        tag = _tag(name)
        above = self.open[-1] if self.open else ""
        self.open.append(tag)
        if self.skipping or tag in SKIPPED:
            self.skipping += 1
        elif tag == "p":
            self.paragraphs.append([[], False])
        elif not self.paragraphs:
            return
        elif above == "pPr" and tag == "pStyle":
            self.paragraphs[-1][1] |= _value(attributes, "val") in self.headings
        elif above == "pPr" and tag == "outlineLvl":
            self.paragraphs[-1][1] |= _is_outline(_value(attributes, "val"))
        elif above == "r" and tag in ("tab", "br", "cr"):  # a "tab" elsewhere defines a tab stop
            self.add(1)
            self.paragraphs[-1][0].append(" ")
        elif above == "r" and tag == "noBreakHyphen":
            self.add(1)
            self.paragraphs[-1][0].append("-")

    def end(self, name):
        tag = self.open.pop()
        if self.skipping:
            self.skipping -= 1
        elif tag == "p":
            pieces, heading = self.paragraphs.pop()
            text = "".join(pieces).strip()
            if not text:
                return
            if heading:
                self.empty_heading()
                self.title, self.has_text = " ".join(text.split()), False
            else:
                self.has_text = True
                self.add(len(self.title) + SECTION_COST)  # the heading is repeated in the answer
                self.sections.append([self.title, text])

    def text(self, data):
        if not self.skipping and self.paragraphs and self.open[-1] == "t":
            self.add(len(data))
            self.paragraphs[-1][0].append(data)


def docx(file, limit):
    """The [heading, text] of each paragraph that is not itself a heading, and [heading, ""] of a heading without
    any."""
    if file.read(len(OFFICE)) == OFFICE:
        raise Refused("password")
    with zipfile.ZipFile(file) as archive:
        headings, room = _heading_styles(archive, XML_LIMIT)
        body = _Body(headings, limit)
        _parse(archive, "word/document.xml", room, body.start, body.end, body.text)
        body.empty_heading()
    return {"sections": body.sections}


def main(argv):
    limit_memory()
    kind, limit = argv[0], int(argv[1])
    try:
        result = {"pdf": pdf, "docx": docx}[kind](os.fdopen(0, "rb"), limit)
        line = json.dumps(result, ensure_ascii=False).encode("utf-8", "replace")
    except Refused as e:
        line = json.dumps({"error": str(e)}).encode()
    except MemoryError:
        line = b'{"error": "memory"}'
    except expat.ExpatError as e:  # out of memory is one of its errors, not a MemoryError
        short = e.code == expat.errors.codes[expat.errors.XML_ERROR_NO_MEMORY]
        line = b'{"error": "memory"}' if short else b'{"error": "damaged"}'
    except Exception:  # whatever a hostile file sets off
        line = b'{"error": "damaged"}'
    sys.stdout.buffer.write(line + b"\n")


if __name__ == "__main__":
    main(sys.argv[1:])
