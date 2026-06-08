"""Convert a StarNote .note archive to a vector PDF."""

from __future__ import annotations

import io
import json
import math
import re
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path

import fitz
import pikepdf


STARNOTE_WIDTH = 2100.0
STARNOTE_HEIGHT = 2970.0
A4_WIDTH = 595.276
A4_HEIGHT = 841.89
UUID_PATTERN = rb"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


@dataclass(frozen=True)
class PenStyle:
    color: tuple[float, float, float]
    opacity: float
    width: float
    shape_type: int


@dataclass(frozen=True)
class ShapeInfo:
    style: PenStyle
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class Stroke:
    page_id: str
    points: tuple[tuple[float, float, int], ...]
    style: PenStyle


@dataclass(frozen=True)
class GraphicLine:
    page_id: str
    start: tuple[float, float]
    end: tuple[float, float]
    style: PenStyle


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ValueError("Truncated protobuf varint")


def _protobuf_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    fields: list[tuple[int, int, int | bytes]] = []
    offset = 0
    while offset < len(data):
        key, offset = _read_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if wire_type == 0:
            value, offset = _read_varint(data, offset)
        elif wire_type == 1:
            value = data[offset : offset + 8]
            offset += 8
        elif wire_type == 2:
            length, offset = _read_varint(data, offset)
            value = data[offset : offset + length]
            offset += length
        elif wire_type == 5:
            value = data[offset : offset + 4]
            offset += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")
        fields.append((number, wire_type, value))
    return fields


def _signed_64(value: int) -> int:
    return value - (1 << 64) if value >= (1 << 63) else value


def _argb_color(argb: int) -> tuple[tuple[float, float, float], float]:
    argb &= 0xFFFFFFFF
    alpha = ((argb >> 24) & 0xFF) / 255.0
    red = ((argb >> 16) & 0xFF) / 255.0
    green = ((argb >> 8) & 0xFF) / 255.0
    blue = (argb & 0xFF) / 255.0
    return (red, green, blue), alpha


def _shape_info(message: bytes) -> tuple[str, ShapeInfo] | None:
    fields = {number: value for number, _wire, value in _protobuf_fields(message)}
    point_id = fields.get(16)
    color_value = fields.get(4)
    width_value = fields.get(5)
    bbox_value = fields.get(7)
    if not isinstance(point_id, bytes) or not isinstance(color_value, int):
        return None
    if not isinstance(width_value, bytes) or len(width_value) != 4:
        return None
    if not isinstance(bbox_value, bytes):
        return None

    color, opacity = _argb_color(_signed_64(color_value))
    width = struct.unpack("<f", width_value)[0]
    shape_type = fields.get(12, 5)
    if not isinstance(shape_type, int):
        shape_type = 5
    bbox_json = json.loads(bbox_value)
    bbox = (
        float(bbox_json["left"]),
        float(bbox_json["top"]),
        float(bbox_json["right"]),
        float(bbox_json["bottom"]),
    )
    return point_id.decode("ascii"), ShapeInfo(
        PenStyle(color, opacity, width, shape_type), bbox
    )


def _load_shapes(zf: zipfile.ZipFile) -> dict[str, list[ShapeInfo]]:
    shapes: dict[str, list[ShapeInfo]] = {}
    messages: list[bytes] = []
    shape_names = [
        name
        for name in zf.namelist()
        if "/shape/" in name and "/stash/" not in name and name.endswith(".zip")
    ]
    for name in shape_names:
        with zipfile.ZipFile(io.BytesIO(zf.read(name))) as shape_zip:
            payload = shape_zip.read(shape_zip.namelist()[0])
        for number, wire_type, value in _protobuf_fields(payload):
            if number != 1 or wire_type != 2 or not isinstance(value, bytes):
                continue
            messages.append(value)

    hidden_ids = {
        fields[1]
        for message in messages
        if (fields := {number: value for number, _wire, value in _protobuf_fields(message)}).get(15)
        == 1
        and isinstance(fields.get(1), bytes)
    }
    for message in messages:
        fields = {number: value for number, _wire, value in _protobuf_fields(message)}
        if fields.get(1) in hidden_ids:
            continue
        result = _shape_info(message)
        if result:
            point_id, shape = result
            shapes.setdefault(point_id, []).append(shape)
    return shapes


def _load_graphic_lines(zf: zipfile.ZipFile) -> list[GraphicLine]:
    records: list[tuple[str, dict[int, int | bytes]]] = []
    for name in zf.namelist():
        if "/shape/" not in name or "/stash/" in name or not name.endswith(".zip"):
            continue
        page_id = name.split("/shape/", 1)[1].split("#", 1)[0]
        with zipfile.ZipFile(io.BytesIO(zf.read(name))) as shape_zip:
            payload = shape_zip.read(shape_zip.namelist()[0])
        for number, wire_type, value in _protobuf_fields(payload):
            if number == 1 and wire_type == 2 and isinstance(value, bytes):
                records.append(
                    (
                        page_id,
                        {
                            field_number: field_value
                            for field_number, _field_wire, field_value in _protobuf_fields(value)
                        },
                    )
                )

    hidden_ids = {
        fields[1]
        for _page_id, fields in records
        if fields.get(15) == 1 and isinstance(fields.get(1), bytes)
    }
    lines: list[GraphicLine] = []
    for page_id, fields in records:
        if fields.get(1) in hidden_ids or fields.get(12) != 40:
            continue
        color_value, width_value = fields.get(4), fields.get(5)
        feature_value, matrix_value = fields.get(20), fields.get(8)
        if not (
            isinstance(color_value, int)
            and isinstance(width_value, bytes)
            and isinstance(feature_value, bytes)
            and isinstance(matrix_value, bytes)
        ):
            continue
        feature = json.loads(feature_value)
        collection = json.loads(feature["featureCollection"])
        coordinates = collection["features"][0]["geometry"]["coordinates"]
        matrix = json.loads(matrix_value)["values"]

        def transform(point: list[float]) -> tuple[float, float]:
            return (
                matrix[0] * point[0] + matrix[2],
                matrix[4] * point[1] + matrix[5],
            )

        color, opacity = _argb_color(_signed_64(color_value))
        width = struct.unpack("<f", width_value)[0]
        style = PenStyle(color, opacity, width, 40)
        lines.append(GraphicLine(page_id, transform(coordinates[0]), transform(coordinates[1]), style))
    return lines


def _valid_point(x: float, y: float, pressure: int, timestamp: int) -> bool:
    return (
        0 <= x <= STARNOTE_WIDTH
        and 0 <= y <= STARNOTE_HEIGHT
        and 0 <= timestamp < 10_000_000
    )


def _decode_point_data(data: bytes) -> list[tuple[tuple[float, float, int], ...]]:
    """Decode StarNote's concatenated, variably aligned point blocks."""

    starts: list[int] = []
    for offset in range(80, len(data) - 15, 4):
        x, y, pressure, timestamp = struct.unpack_from(">2f2I", data, offset)
        if not _valid_point(x, y, pressure, timestamp):
            continue
        previous_valid = False
        previous_timestamp = -1
        if offset >= 96:
            px, py, pp, previous_timestamp = struct.unpack_from(">2f2I", data, offset - 16)
            previous_valid = _valid_point(px, py, pp, previous_timestamp)
        if not previous_valid or timestamp <= previous_timestamp:
            starts.append(offset)

    strokes: list[tuple[tuple[float, float, int], ...]] = []
    for start in starts:
        points: list[tuple[float, float, int]] = []
        previous_timestamp = -1
        for offset in range(start, len(data) - 15, 16):
            x, y, pressure, timestamp = struct.unpack_from(">2f2I", data, offset)
            if not _valid_point(x, y, pressure, timestamp):
                break
            if points and (timestamp == 0 or timestamp < previous_timestamp):
                break
            points.append((x, y, pressure & 0xFFFF))
            previous_timestamp = timestamp
        if points:
            strokes.append(tuple(points))
    return strokes


def _bbox(points: tuple[tuple[float, float, int], ...]) -> tuple[float, float, float, float]:
    return (
        min(point[0] for point in points),
        min(point[1] for point in points),
        max(point[0] for point in points),
        max(point[1] for point in points),
    )


def _bbox_distance(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    return sum(abs(a - b) for a, b in zip(first, second))


def _points_inside_shape(
    points: tuple[tuple[float, float, int], ...], shape: ShapeInfo
) -> tuple[tuple[float, float, int], ...]:
    left, top, right, bottom = shape.bbox
    margin = 0.5
    return tuple(
        point
        for point in points
        if left - margin <= point[0] <= right + margin
        and top - margin <= point[1] <= bottom + margin
    )


def _load_strokes(
    zf: zipfile.ZipFile, shapes: dict[str, list[ShapeInfo]]
) -> list[Stroke]:
    strokes: list[Stroke] = []
    for name in zf.namelist():
        if "/point/" not in name or "/stash/" in name or not name.endswith("#points"):
            continue
        match = re.search(rb"/point/(" + UUID_PATTERN + rb")/[^#]+#(" + UUID_PATTERN + rb")#points$", name.encode())
        if not match:
            continue
        page_id = match.group(1).decode("ascii")
        point_id = match.group(2).decode("ascii")
        point_shapes = shapes.get(point_id, [])
        if not point_shapes:
            continue
        unmatched = list(point_shapes)
        for points in _decode_point_data(zf.read(name)):
            if not unmatched:
                break
            candidates = [
                (shape, fitted)
                for shape in unmatched
                if (fitted := _points_inside_shape(points, shape))
            ]
            if not candidates:
                continue
            match, fitted_points = min(
                candidates,
                key=lambda item: _bbox_distance(_bbox(item[1]), item[0].bbox),
            )
            distance = _bbox_distance(_bbox(fitted_points), match.bbox)
            maximum_distance = 20.0 if len(fitted_points) == 1 else 2.0
            if distance > maximum_distance:
                continue
            unmatched.remove(match)
            strokes.append(Stroke(page_id, fitted_points, match.style))
    return strokes


def _page_order(zf: zipfile.ZipFile) -> list[str]:
    name = next(
        (item for item in zf.namelist() if item.endswith("/note/pb/note_info")), None
    )
    if not name:
        return []
    matches = re.findall(rb'\{"pageNameList"\s*:\s*(\[[^\]]*\])\}', zf.read(name))
    for match in matches:
        page_ids = json.loads(match)
        if page_ids:
            return page_ids
    return []


def _source_page_map(zf: zipfile.ZipFile) -> dict[str, int]:
    name = next(
        (
            item
            for item in zf.namelist()
            if "/virtual/page/pb/" in item and not item.endswith("/")
        ),
        None,
    )
    if not name:
        return {}
    pattern = re.compile(
        rb"(" + UUID_PATTERN + rb").{0,700}?\"pageIndex\"\s*:\s*(\d+)", re.DOTALL
    )
    return {
        match.group(1).decode("ascii"): int(match.group(2))
        for match in pattern.finditer(zf.read(name))
    }


def _embedded_pdf(zf: zipfile.ZipFile) -> bytes:
    name = next(
        (
            item
            for item in zf.namelist()
            if "/resource/content/" in item and item.lower().endswith(".pdf")
        ),
        None,
    )
    if not name:
        raise ValueError("The .note archive does not contain an embedded PDF")
    return zf.read(name)


def _note_info_records(zf: zipfile.ZipFile) -> list[dict[int, int | bytes]]:
    name = next(
        (item for item in zf.namelist() if item.endswith("/note/pb/note_info")), None
    )
    if not name:
        return []
    return [
        {
            field_number: field_value
            for field_number, _field_wire, field_value in _protobuf_fields(value)
        }
        for number, wire_type, value in _protobuf_fields(zf.read(name))
        if number == 1 and wire_type == 2 and isinstance(value, bytes)
    ]


def get_starnote_client_path(note_path: str | Path) -> str:
    """Return the client-visible path stored in a StarNote .note archive.

    The target archive contains the document and its parent chain IDs. This
    function also scans sibling .note files for matching folder records so it
    can resolve ancestor names omitted from the target archive.
    """

    note_path = Path(note_path)
    if not note_path.is_file():
        raise FileNotFoundError(note_path)

    with zipfile.ZipFile(note_path) as zf:
        root_id = next(
            (name.split("/", 1)[0] for name in zf.namelist() if "/" in name), None
        )
        target_records = _note_info_records(zf)

    # Prefer records from the target archive, then fill missing ancestor
    # records from other StarNote exports in the same directory.
    by_id: dict[str, dict[int, int | bytes]] = {}
    for candidate in [note_path, *sorted(note_path.parent.glob("*.note"))]:
        try:
            with zipfile.ZipFile(candidate) as zf:
                records = target_records if candidate == note_path else _note_info_records(zf)
        except (OSError, zipfile.BadZipFile):
            continue
        for record in records:
            record_id = record.get(1)
            if isinstance(record_id, bytes):
                by_id.setdefault(record_id.decode("utf-8"), record)

    current = by_id.get(root_id or "")
    if current is None and target_records:
        current = target_records[0]
    if current is None:
        raise ValueError("The .note archive does not contain document path metadata")

    components: list[str] = []
    visited: set[str] = set()
    while current is not None:
        record_id = current.get(1)
        name = current.get(6)
        if isinstance(name, bytes):
            components.append(name.decode("utf-8"))
        if not isinstance(record_id, bytes):
            break
        decoded_id = record_id.decode("utf-8")
        if decoded_id in visited:
            break
        visited.add(decoded_id)
        parent_id = current.get(4)
        if not isinstance(parent_id, bytes):
            break
        current = by_id.get(parent_id.decode("utf-8"))

    if not components:
        raise ValueError("The .note archive does not contain a client-visible name")
    return "/".join(reversed(components))


def _create_document(
    source_data: bytes, page_order: list[str], source_pages: dict[str, int]
) -> fitz.Document:
    source = fitz.open(stream=source_data, filetype="pdf")
    output = fitz.open()
    for page_id in page_order:
        source_index = source_pages.get(page_id)
        if source_index is None:
            output.new_page(width=A4_WIDTH, height=A4_HEIGHT)
        else:
            output.insert_pdf(source, from_page=source_index, to_page=source_index)
    source.close()
    return output


def _page_geometry(page: pikepdf.Page) -> tuple[float, float, float]:
    media_box = [float(value) for value in page.obj["/MediaBox"]]
    left, bottom, right, top = media_box
    scale = (right - left) / STARNOTE_WIDTH
    return left, top, scale


def _stroke_samples(
    stroke: Stroke, left: float, top: float, scale: float
) -> list[tuple[float, float, float]]:
    # StarNote's editable PDF exporter expands the recorded brush width slightly.
    # This factor is calibrated against the matching official editable export.
    base_width = stroke.style.width * scale * 1.21
    return [
        (
            left + x * scale,
            top - y * scale,
            base_width * max(0.08, pressure / 32767.0) / 2,
        )
        for x, y, pressure in stroke.points
    ]


def _circle_commands(x: float, y: float, radius: float) -> list[str]:
    # Four cubic Bezier arcs form a smooth circle.
    control = radius * 0.5522847498307936
    return [
        f"{_format_number(x + radius)} {_format_number(y)} m",
        f"{_format_number(x + radius)} {_format_number(y + control)} "
        f"{_format_number(x + control)} {_format_number(y + radius)} "
        f"{_format_number(x)} {_format_number(y + radius)} c",
        f"{_format_number(x - control)} {_format_number(y + radius)} "
        f"{_format_number(x - radius)} {_format_number(y + control)} "
        f"{_format_number(x - radius)} {_format_number(y)} c",
        f"{_format_number(x - radius)} {_format_number(y - control)} "
        f"{_format_number(x - control)} {_format_number(y - radius)} "
        f"{_format_number(x)} {_format_number(y - radius)} c",
        f"{_format_number(x + control)} {_format_number(y - radius)} "
        f"{_format_number(x + radius)} {_format_number(y - control)} "
        f"{_format_number(x + radius)} {_format_number(y)} c",
        "h",
    ]


def _stroke_fill_commands(samples: list[tuple[float, float, float]]) -> list[str]:
    commands: list[str] = []
    for x, y, radius in samples:
        commands.extend(_circle_commands(x, y, radius))

    for first, second in zip(samples, samples[1:]):
        x1, y1, radius1 = first
        x2, y2, radius2 = second
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1e-8:
            continue
        nx, ny = -dy / length, dx / length
        corners = [
            (x1 + nx * radius1, y1 + ny * radius1),
            (x1 - nx * radius1, y1 - ny * radius1),
            (x2 - nx * radius2, y2 - ny * radius2),
            (x2 + nx * radius2, y2 + ny * radius2),
        ]
        commands.append(f"{_format_number(corners[0][0])} {_format_number(corners[0][1])} m")
        commands.extend(
            f"{_format_number(x)} {_format_number(y)} l" for x, y in corners[1:]
        )
        commands.append("h")
    return commands


def _format_number(value: float) -> str:
    return f"{value:.5f}".rstrip("0").rstrip(".")


def _add_editable_annotations(
    pdf_path: Path,
    page_order: list[str],
    strokes: list[Stroke],
    graphic_lines: list[GraphicLine],
) -> None:
    page_indexes = {page_id: index for index, page_id in enumerate(page_order)}
    with pikepdf.Pdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        for stroke in strokes:
            page_index = page_indexes.get(stroke.page_id)
            if page_index is None:
                continue
            page = pdf.pages[page_index]
            left, top, scale = _page_geometry(page)
            samples = _stroke_samples(stroke, left, top, scale)
            if not samples:
                continue
            xs = [x - radius for x, _y, radius in samples] + [
                x + radius for x, _y, radius in samples
            ]
            ys = [y - radius for _x, y, radius in samples] + [
                y + radius for _x, y, radius in samples
            ]
            padding = 5.0
            bbox = [
                min(xs) - padding,
                min(ys) - padding,
                max(xs) + padding,
                max(ys) + padding,
            ]
            red, green, blue = stroke.style.color
            path = _stroke_fill_commands(samples)
            content = (
                f"/GS gs\n{_format_number(red)} {_format_number(green)} "
                f"{_format_number(blue)} rg\n"
                + "\n".join(path)
                + "\nf\n"
            ).encode("ascii")
            appearance = pdf.make_stream(content)
            appearance.Type = pikepdf.Name.XObject
            appearance.Subtype = pikepdf.Name.Form
            appearance.FormType = 1
            appearance.BBox = pikepdf.Array(bbox)
            appearance.Matrix = pikepdf.Array([1, 0, 0, 1, 0, 0])
            appearance.Resources = pikepdf.Dictionary(
                ExtGState=pikepdf.Dictionary(
                    GS=pikepdf.Dictionary(
                        Type=pikepdf.Name.ExtGState,
                        ca=stroke.style.opacity,
                        CA=stroke.style.opacity,
                    )
                )
            )
            annotation = pikepdf.Dictionary(
                Type=pikepdf.Name.Annot,
                Subtype=pikepdf.Name.Stamp,
                Rect=pikepdf.Array(bbox),
                F=4,
                C=pikepdf.Array(stroke.style.color),
                CA=stroke.style.opacity,
                BS=pikepdf.Dictionary(W=stroke.style.width * scale),
                AP=pikepdf.Dictionary(N=appearance),
            )
            if "/Annots" not in page.obj:
                page.Annots = pikepdf.Array()
            page.Annots.append(pdf.make_indirect(annotation))

        for line in graphic_lines:
            page_index = page_indexes.get(line.page_id)
            if page_index is None:
                continue
            page = pdf.pages[page_index]
            left, top, scale = _page_geometry(page)
            start = (left + line.start[0] * scale, top - line.start[1] * scale)
            end = (left + line.end[0] * scale, top - line.end[1] * scale)
            width = line.style.width * scale
            padding = width / 2
            bbox = [
                min(start[0], end[0]) - padding,
                min(start[1], end[1]) - padding,
                max(start[0], end[0]) + padding,
                max(start[1], end[1]) + padding,
            ]
            red, green, blue = line.style.color
            content = (
                f"/GS gs {_format_number(red)} {_format_number(green)} "
                f"{_format_number(blue)} RG\n{_format_number(width)} w\n"
                f"{_format_number(start[0])} {_format_number(start[1])} m\n"
                f"{_format_number(end[0])} {_format_number(end[1])} l S\n"
            ).encode("ascii")
            appearance = pdf.make_stream(content)
            appearance.Type = pikepdf.Name.XObject
            appearance.Subtype = pikepdf.Name.Form
            appearance.FormType = 1
            appearance.BBox = pikepdf.Array(bbox)
            appearance.Matrix = pikepdf.Array([1, 0, 0, 1, 0, 0])
            appearance.Resources = pikepdf.Dictionary(
                ExtGState=pikepdf.Dictionary(
                    GS=pikepdf.Dictionary(
                        Type=pikepdf.Name.ExtGState,
                        CA=line.style.opacity,
                    )
                )
            )
            annotation = pikepdf.Dictionary(
                Type=pikepdf.Name.Annot,
                Subtype=pikepdf.Name.Line,
                Rect=pikepdf.Array(bbox),
                L=pikepdf.Array([*start, *end]),
                F=4,
                C=pikepdf.Array(line.style.color),
                CA=line.style.opacity,
                BS=pikepdf.Dictionary(W=width),
                AP=pikepdf.Dictionary(N=appearance),
            )
            if "/Annots" not in page.obj:
                page.Annots = pikepdf.Array()
            page.Annots.append(pdf.make_indirect(annotation))
        pdf.save(pdf_path)


def starnote2pdf(note_path: str | Path, pdf_path: str | Path) -> None:
    """Convert a StarNote .note file to a fully vector PDF."""

    note_path = Path(note_path)
    pdf_path = Path(pdf_path)
    if not note_path.is_file():
        raise FileNotFoundError(note_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(note_path) as zf:
        page_order = _page_order(zf)
        source_pages = _source_page_map(zf)
        shapes = _load_shapes(zf)
        strokes = _load_strokes(zf, shapes)
        graphic_lines = _load_graphic_lines(zf)
        if not page_order:
            page_order = sorted(set(source_pages) | {stroke.page_id for stroke in strokes})
        document = _create_document(_embedded_pdf(zf), page_order, source_pages)

    document.save(pdf_path, garbage=4, deflate=True)
    document.close()
    _add_editable_annotations(pdf_path, page_order, strokes, graphic_lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("note_path", help="Input StarNote .note file")
    parser.add_argument("pdf_path", help="Output PDF file")
    arguments = parser.parse_args()
    starnote2pdf(arguments.note_path, arguments.pdf_path)
