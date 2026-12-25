"""What of a PDF may be read: protection by its owner, and layers that are switched off. Both are told by pypdf."""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO

from .document_base import DocumentParseError

COPYING_FORBIDDEN = "pdf_copying_forbidden"
OFF = "LocalCrawlerOff"              # the mark that `mark_hidden_layers` leaves in the file for the layout reader
_ANNOT_HIDDEN = 2
_MAX_DEPTH = 20


def open_reader(content: bytes) -> tuple:
    """The file as a pypdf reader, and whether it is protected although everybody may open it and copy its text.

    This is the one place that lets a protected file pass; the processes that open the file again are told so.
    """
    from pypdf import PdfReader
    from pypdf.constants import UserAccessPermissions
    from pypdf.errors import DependencyError

    try:
        reader = PdfReader(BytesIO(content), strict=False)
        if not reader.is_encrypted:
            return reader, False
        opened = reader.decrypt("")
    except (NotImplementedError, DependencyError):      # a certificate or a cipher of its own instead of a password
        opened = 0
    if not opened:
        raise DocumentParseError("암호를 입력해야 열리는 PDF입니다. 암호를 푼 파일이 필요합니다.",
                                 code="encrypted_document", diagnostic="pdf_password_needed")
    if UserAccessPermissions.EXTRACT not in reader.user_access_permissions or reader.are_permissions_valid is False:
        raise DocumentParseError("작성자가 글자 복사를 금지한 PDF라서 읽지 않습니다.",
                                 code="encrypted_document", diagnostic=COPYING_FORBIDDEN)
    return reader, True


def layer_test(reader) -> Callable[[object], bool] | None:
    """Tells of an /OC entry whether a viewer hides what belongs to it. None if every layer is on."""
    properties = _get(_get(reader.trailer, "/Root"), "/OCProperties")
    config = _get(properties, "/D")
    layers = {_id(layer) for layer in _entries(properties, "/OCGs")}
    listed = {key: {_id(layer) for layer in _entries(config, key)} for key in ("/ON", "/OFF")}
    off = listed["/OFF"] | (layers - listed["/ON"] if _get(config, "/BaseState") == "/OFF" else set())
    if not off:
        return None

    def shown(entry, depth: int = 0) -> bool:
        layer = _resolve(entry)
        if depth > _MAX_DEPTH or layer is None:
            return True
        if isinstance(layer, list):                     # an expression: [/And …], [/Or …], [/Not …]
            values = [shown(part, depth + 1) for part in layer[1:]]
            return not any(values) if layer[0] == "/Not" else all(values) if layer[0] == "/And" else any(values)
        if _get(layer, "/Type") != "/OCMD":
            return _id(entry) not in off
        if expression := _get(layer, "/VE"):
            return shown(expression, depth + 1)
        members = layer.raw_get("/OCGs") if "/OCGs" in layer else []
        members = _resolve(members) if isinstance(_resolve(members), list) else [members]
        states = [shown(member, depth + 1) for member in members if _resolve(member) is not None]
        policy = _get(layer, "/P")
        return not states or (all(states) if policy == "/AllOn" else not all(states) if policy == "/AnyOff"
                              else not any(states) if policy == "/AllOff" else any(states))

    return lambda entry: not shown(entry)


def mark_hidden_layers(content: bytes, reader, hidden: Callable[[object], bool]) -> bytes:
    """The file with an update at its end that marks what stands on layers that are off.

    PDFium gives the text of every layer and does not say which it is. It does tell the entries of a marked section, so the
    layer gets one, the content of a form on such a layer becomes a marked section, and an annotation is hidden.
    """
    from pypdf.generic import DictionaryObject, IndirectObject, NameObject, NumberObject, StreamObject

    mark = DictionaryObject({NameObject("/" + OFF): NumberObject(1)})
    changed: dict[tuple[int, int], object] = {}
    seen: set[tuple[int, int]] = set()
    holders = list(reader.pages)
    while holders:
        holder = holders.pop()
        for note in _entries(holder, "/Annots"):
            value = _resolve(note)
            if isinstance(note, IndirectObject) and value is not None and "/OC" in value and hidden(value.raw_get("/OC")):
                changed[_id(note)] = DictionaryObject(value | {NameObject("/F"): NumberObject(_ANNOT_HIDDEN)})
        resources = _get(holder, "/Resources")
        for layer in _raw_values(_get(resources, "/Properties")):
            if isinstance(layer, IndirectObject) and hidden(layer):
                changed[_id(layer)] = mark
        for entry in _raw_values(_get(resources, "/XObject")):
            form = _resolve(entry)
            if _id(entry) in seen or _get(form, "/Subtype") != "/Form":
                continue
            seen.add(_id(entry))
            holders.append(form)
            if "/OC" in form and hidden(form.raw_get("/OC")):
                wrapped = StreamObject()
                wrapped.update({key: value for key, value in form.items() if key not in ("/Filter", "/DecodeParms", "/Length")})
                wrapped.set_data(b"/OC <</%s 1>> BDC\n" % OFF.encode() + form.get_data() + b"\nEMC")
                changed[_id(entry)] = wrapped
    return _updated(content, reader, changed) if changed else content


def _updated(content: bytes, reader, changed: dict[tuple[int, int], object]) -> bytes:
    """The file with other objects at its end, and a table of them of the kind that the file has: PDFium mixes none."""
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject

    out, start = BytesIO(), content.find(b"%PDF-")          # places are counted from the head of the file
    out.write(content + b"\n")
    places = {}
    for (number, generation), value in changed.items():
        places[number, generation] = out.tell() - start
        out.write(b"%d %d obj\n" % (number, generation))
        if reader.is_encrypted:
            value = reader._encryption.encrypt_object(value, number, generation)
        value.write_to_stream(out)
        out.write(b"\nendobj\n")
    trailer = DictionaryObject({NameObject(key): reader.trailer.raw_get(key)
                                for key in ("/Root", "/Encrypt", "/ID", "/Size", "/Info") if key in reader.trailer})
    trailer[NameObject("/Prev")] = NumberObject(reader._startxref)
    at = out.tell() - start
    if content[start + reader._startxref:][:20].lstrip().startswith(b"xref"):
        out.write(b"xref\n" + b"".join(b"%d 1\n%010d %05d n \n" % (number, place, generation)
                                       for (number, generation), place in sorted(places.items())) + b"trailer\n")
        trailer.write_to_stream(out)
    else:
        number = int(trailer["/Size"])
        places[number, 0] = at
        table = StreamObject()
        table.update(trailer | {
            NameObject("/Type"): NameObject("/XRef"), NameObject("/Size"): NumberObject(number + 1),
            NameObject("/W"): ArrayObject(map(NumberObject, (1, 8, 2))),
            NameObject("/Index"): ArrayObject(NumberObject(value) for key, _ in sorted(places) for value in (key, 1))})
        table.set_data(b"".join(b"\1" + place.to_bytes(8, "big") + generation.to_bytes(2, "big")
                                for (_, generation), place in sorted(places.items())))
        out.write(b"%d 0 obj\n" % number)
        table.write_to_stream(out)
        out.write(b"\nendobj")
    out.write(b"\nstartxref\n%d\n%%%%EOF\n" % at)
    return out.getvalue()


def _resolve(value):
    value = value.get_object() if hasattr(value, "get_object") else value
    return None if type(value).__name__ == "NullObject" else value


def _get(holder, key: str):
    """An entry of a dictionary, or None if there is neither."""
    holder = _resolve(holder)
    return _resolve(holder.get(key)) if isinstance(holder, dict) else None


def _entries(holder, key: str) -> list:
    value = _get(holder, key)
    return value if isinstance(value, list) else []


def _raw_values(holder) -> list:
    return list(dict.values(holder)) if isinstance(holder, dict) else []


def _id(entry) -> tuple[int, int]:
    """What names an object of the file; a direct value has only itself."""
    return (entry.idnum, entry.generation) if hasattr(entry, "idnum") else (-1, id(entry))
