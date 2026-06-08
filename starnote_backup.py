"""Inspect StarNote backup archives without extracting their contents."""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

import fitz

import starnote2pdf as starnote_converter


WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}
BACKUP_UUID_PATTERN = (
    rb"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
)


@dataclass(frozen=True)
class BackupItem:
    item_id: str
    parent_id: str | None
    name: str
    path: str
    kind: str
    archive_name: str | None = None


@dataclass(frozen=True)
class BackupConversionResult:
    converted: dict[str, str]
    failed: dict[str, str]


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


def _message_dict(data: bytes) -> dict[int, int | bytes]:
    return {number: value for number, _wire_type, value in _protobuf_fields(data)}


def _decode_text(value: int | bytes | None) -> str | None:
    return value.decode("utf-8") if isinstance(value, bytes) else None


def _folder_records(backup: zipfile.ZipFile) -> dict[str, dict[int, int | bytes]]:
    metadata_name = next(
        (
            name
            for name in backup.namelist()
            if name.startswith("userData/note/pb/") and not name.endswith("/")
        ),
        None,
    )
    if metadata_name is None:
        raise ValueError("The backup does not contain userData note metadata")

    top_level = _message_dict(backup.read(metadata_name))
    folder_group = top_level.get(6)
    if not isinstance(folder_group, bytes):
        return {}

    records: dict[str, dict[int, int | bytes]] = {}
    for number, wire_type, value in _protobuf_fields(folder_group):
        if number != 1 or wire_type != 2 or not isinstance(value, bytes):
            continue
        record = _message_dict(value)
        item_id = _decode_text(record.get(1))
        if item_id:
            records[item_id] = record
    return records


def _document_record(note_data: bytes) -> dict[int, int | bytes] | None:
    with zipfile.ZipFile(io.BytesIO(note_data)) as note:
        metadata_name = next(
            (name for name in note.namelist() if name.endswith("/note/pb/note_info")),
            None,
        )
        if metadata_name is None:
            return None
        for number, wire_type, value in _protobuf_fields(note.read(metadata_name)):
            if number == 1 and wire_type == 2 and isinstance(value, bytes):
                return _message_dict(value)
    return None


def _resolve_path(
    item_id: str, records: dict[str, dict[int, int | bytes]]
) -> str:
    components: list[str] = []
    visited: set[str] = set()
    current_id: str | None = item_id
    while current_id and current_id not in visited:
        visited.add(current_id)
        record = records.get(current_id)
        if record is None:
            break
        name = _decode_text(record.get(6))
        if name:
            components.append(name)
        current_id = _decode_text(record.get(4))
    return "/".join(reversed(components))


def analyze_starnote_backup(backup_path: str | Path) -> list[BackupItem]:
    """Return all recoverable folders and documents from a StarNote backup."""

    backup_path = Path(backup_path)
    if not backup_path.is_file():
        raise FileNotFoundError(backup_path)

    with zipfile.ZipFile(backup_path) as backup:
        folder_records = _folder_records(backup)
        all_records = dict(folder_records)
        documents: list[tuple[str, dict[int, int | bytes]]] = []

        for entry in backup.infolist():
            if "/" in entry.filename or not entry.filename.endswith(".note"):
                continue
            record = _document_record(backup.read(entry))
            if record is None:
                continue
            item_id = _decode_text(record.get(1))
            if not item_id:
                continue
            all_records[item_id] = record
            documents.append((entry.filename, record))

    items: list[BackupItem] = []
    for item_id, record in folder_records.items():
        items.append(
            BackupItem(
                item_id=item_id,
                parent_id=_decode_text(record.get(4)),
                name=_decode_text(record.get(6)) or item_id,
                path=_resolve_path(item_id, all_records),
                kind="folder",
            )
        )
    for archive_name, record in documents:
        item_id = _decode_text(record.get(1))
        if item_id is None:
            continue
        items.append(
            BackupItem(
                item_id=item_id,
                parent_id=_decode_text(record.get(4)),
                name=_decode_text(record.get(6)) or Path(archive_name).stem,
                path=_resolve_path(item_id, all_records),
                kind="note",
                archive_name=archive_name,
            )
        )
    return sorted(items, key=lambda item: (item.path.casefold(), item.kind))


def get_backup_note_paths(backup_path: str | Path) -> dict[str, str]:
    """Map each embedded .note filename to its full client filesystem path."""

    return {
        item.archive_name: item.path
        for item in analyze_starnote_backup(backup_path)
        if item.kind == "note" and item.archive_name is not None
    }


def get_note_path_from_backup(backup_path: str | Path, note_name: str) -> str:
    """Return the client filesystem path of an embedded backup note."""

    paths = get_backup_note_paths(backup_path)
    if note_name in paths:
        return paths[note_name]
    matches = [path for name, path in paths.items() if Path(name).stem == Path(note_name).stem]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise KeyError(f"Note not found in backup: {note_name}")
    raise ValueError(f"Multiple notes match: {note_name}")


def _safe_component(name: str) -> str:
    component = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not component:
        component = "_"
    if component.upper() in WINDOWS_RESERVED_NAMES:
        component += "_"
    return component


def _safe_relative_path(client_path: str) -> Path:
    return Path(*(_safe_component(component) for component in client_path.split("/") if component))


def _unique_pdf_path(
    root: Path, relative_path: Path, item_id: str, claimed: set[Path]
) -> Path:
    candidate = root / relative_path.parent / f"{relative_path.name}.pdf"
    if candidate not in claimed:
        claimed.add(candidate)
        return candidate
    candidate = candidate.with_name(f"{candidate.stem} [{item_id[:8]}].pdf")
    claimed.add(candidate)
    return candidate


def _ensure_embedded_pdf(note_path: Path) -> None:
    with zipfile.ZipFile(note_path) as note:
        if any(
            "/resource/content/" in name and name.lower().endswith(".pdf")
            for name in note.namelist()
        ):
            return

    document = fitz.open()
    document.new_page(width=595.276, height=841.89)
    blank_pdf = document.tobytes(garbage=4, deflate=True)
    document.close()
    with zipfile.ZipFile(note_path, "a", compression=zipfile.ZIP_DEFLATED) as note:
        note.writestr("__backup2pdf__/resource/content/blank.pdf", blank_pdf)


def _replace_embedded_pdf_with_blank(note_path: Path) -> None:
    replacement = note_path.with_suffix(".replacement.note")
    with zipfile.ZipFile(note_path) as source, zipfile.ZipFile(
        replacement, "w", compression=zipfile.ZIP_DEFLATED
    ) as target:
        for entry in source.infolist():
            if "/resource/content/" in entry.filename and entry.filename.lower().endswith(".pdf"):
                continue
            target.writestr(entry, source.read(entry))
    replacement.replace(note_path)
    _ensure_embedded_pdf(note_path)


def _has_supported_annotations(note_path: Path) -> bool:
    with zipfile.ZipFile(note_path) as note:
        return any(
            ("/point/" in name and name.endswith("#points"))
            or ("/shape/" in name and name.endswith(".zip"))
            for name in note.namelist()
        )


def _format_pdf_number(value: float) -> str:
    text = f"{value:.5f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _convert_backup_note(note_path: Path, output_path: Path) -> None:
    original_uuid_pattern = starnote_converter.UUID_PATTERN
    original_number_formatter = starnote_converter._format_number
    try:
        starnote_converter.UUID_PATTERN = BACKUP_UUID_PATTERN
        starnote_converter._format_number = _format_pdf_number
        starnote_converter.starnote2pdf(note_path, output_path)
    finally:
        starnote_converter.UUID_PATTERN = original_uuid_pattern
        starnote_converter._format_number = original_number_formatter


def backup2pdf(backup_file_path: str | Path, root: str | Path) -> BackupConversionResult:
    """Rebuild a StarNote backup's file tree under root and convert every note."""

    backup_file_path = Path(backup_file_path)
    root = Path(root)
    if not backup_file_path.is_file():
        raise FileNotFoundError(backup_file_path)
    root.mkdir(parents=True, exist_ok=True)

    items = analyze_starnote_backup(backup_file_path)
    for item in items:
        if item.kind == "folder":
            (root / _safe_relative_path(item.path)).mkdir(parents=True, exist_ok=True)

    converted: dict[str, str] = {}
    failed: dict[str, str] = {}
    claimed: set[Path] = set()
    notes = [item for item in items if item.kind == "note" and item.archive_name]

    with zipfile.ZipFile(backup_file_path) as backup, tempfile.TemporaryDirectory() as temp:
        temp_root = Path(temp)
        for index, item in enumerate(notes):
            assert item.archive_name is not None
            output_path = _unique_pdf_path(
                root, _safe_relative_path(item.path), item.item_id, claimed
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_note = temp_root / f"{index:04d}.note"
            try:
                with backup.open(item.archive_name) as source, temporary_note.open("wb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                _ensure_embedded_pdf(temporary_note)
                try:
                    _convert_backup_note(temporary_note, output_path)
                except Exception:
                    output_path.unlink(missing_ok=True)
                    if not _has_supported_annotations(temporary_note):
                        raise
                    _replace_embedded_pdf_with_blank(temporary_note)
                    _convert_backup_note(temporary_note, output_path)
                converted[item.archive_name] = str(output_path)
            except Exception as error:
                output_path.unlink(missing_ok=True)
                failed[item.archive_name] = f"{type(error).__name__}: {error}"
            finally:
                temporary_note.unlink(missing_ok=True)

    return BackupConversionResult(converted=converted, failed=failed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup_path", help="StarNote backup .note file")
    parser.add_argument("--note", help="Print only the path of one embedded note")
    parser.add_argument("--to-pdf", metavar="ROOT", help="Rebuild the tree and convert notes")
    parser.add_argument("--json", action="store_true", help="Print all records as JSON")
    arguments = parser.parse_args()

    if arguments.to_pdf:
        result = backup2pdf(arguments.backup_path, arguments.to_pdf)
        print(f"Converted: {len(result.converted)}")
        print(f"Failed: {len(result.failed)}")
        for name, error in result.failed.items():
            print(f"FAILED {name}: {error}")
        return

    if arguments.note:
        print(get_note_path_from_backup(arguments.backup_path, arguments.note))
        return

    items = analyze_starnote_backup(arguments.backup_path)
    if arguments.json:
        print(json.dumps([asdict(item) for item in items], ensure_ascii=False, indent=2))
        return
    for item in items:
        print(f"{item.kind:6} {item.path}")


if __name__ == "__main__":
    main()
