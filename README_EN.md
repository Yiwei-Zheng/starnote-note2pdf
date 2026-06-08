# StarNote Note to PDF

English | [中文](README.md) | [Disclaimer](DISCLAIMER_EN.md)

Convert individual StarNote `.note` exports or complete StarNote backups into sharp, editable vector PDFs.

The converter preserves the original PDF pages, page order, colored handwriting, opacity, pen pressure, and line shapes whenever possible. Neither the original PDF nor handwriting is rasterized, so source text remains selectable and handwriting stays sharp when zoomed.

## Features

- Convert an individual StarNote `.note` file to PDF
- Batch-convert a complete StarNote backup while rebuilding its client folder tree
- Correctly position handwriting on different page sizes, including A4 and Letter
- Preserve colored freehand strokes, opacity, width, pressure, and lines
- Store each stroke as an independent PDF annotation that can be selected, moved, or deleted
- Recover the StarNote client path of an individual export or a note inside a backup
- Support handwritten-only backup notes without an embedded PDF

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Main dependencies:

- [PyMuPDF](https://pymupdf.readthedocs.io/)
- [pikepdf](https://pikepdf.readthedocs.io/)

## Convert One Note

### Python API

```python
from starnote2pdf import starnote2pdf

starnote2pdf("input.note", "output.pdf")
```

Function signature:

```python
starnote2pdf(note_path, pdf_path)
```

The output directory is created automatically when necessary.

### Command Line

```powershell
.\.venv\Scripts\python starnote2pdf.py input.note output.pdf
```

## Recover an Individual Note Path

```python
from starnote2pdf import get_starnote_client_path

path = get_starnote_client_path("input.note")
print(path)
```

`get_starnote_client_path()` reads folder IDs from the target `.note` and scans other `.note` files in the same directory to resolve ancestor folder names. The returned path may be incomplete when the required ancestor records are unavailable.

## Process a Complete Backup

A complete StarNote backup is also a `.note` file, but its outer archive contains multiple independent notes, complete folder metadata, and other user data.

### Batch Convert and Rebuild the Folder Tree

```python
from starnote_backup import backup2pdf

result = backup2pdf(
    backup_file_path="backup.note",
    root="output",
)

print(result.converted)
print(result.failed)
```

`backup2pdf()`:

- Rebuilds the StarNote client folder tree under `root`
- Converts every note into its corresponding directory
- Sanitizes invalid Windows filenames and prevents filename collisions
- Creates blank base pages for handwritten-only notes
- Continues converting other notes when one conversion fails

It returns a `BackupConversionResult`:

```python
result.converted  # {embedded .note filename: output PDF path}
result.failed     # {embedded .note filename: failure reason}
```

Command-line usage:

```powershell
.\.venv\Scripts\python starnote_backup.py backup.note --to-pdf output
```

### Inspect a Backup

```python
from starnote_backup import (
    analyze_starnote_backup,
    get_backup_note_paths,
    get_note_path_from_backup,
)

items = analyze_starnote_backup("backup.note")
paths = get_backup_note_paths("backup.note")
path = get_note_path_from_backup("backup.note", "example.note")
```

Equivalent command-line operations:

```powershell
# Print the file tree
.\.venv\Scripts\python starnote_backup.py backup.note

# Print JSON records
.\.venv\Scripts\python starnote_backup.py backup.note --json

# Find one note's client path
.\.venv\Scripts\python starnote_backup.py backup.note --note example.note
```

## Conversion Details

- Freehand strokes are generated from smooth Bezier brush samples and continuous joins, not low-resolution polygons or bitmaps.
- Freehand strokes are stored as independent `/Stamp` annotations and lines as `/Line` annotations.
- Historical records in `stash`, hidden shapes, and deleted shapes are excluded.
- Backup conversion supports both standard UUIDs and StarNote's 32-character page IDs.
- If an embedded PDF is damaged but recoverable annotations exist, backup conversion attempts to preserve them on blank pages.
- If an embedded PDF is damaged and no annotations can be recovered, the note is reported in `result.failed`.

## Current Limitations

- The converter primarily restores freehand strokes and lines. Other StarNote shape types may not be exported.
- PDF object ordering, compression, and metadata differ from the official exporter, so output file hashes will not match.
- The converter depends on StarNote's current internal format and may require updates after client format changes.

## Disclaimer

This project is intended to help users convert StarNote data that they lawfully obtained and are authorized to access and process, for purposes such as personal backup, data portability, and format conversion. It does not provide functionality for bypassing encryption, DRM, access controls, account permissions, or other technical protection measures.

Users are responsible for ensuring that they have the legal right to process all input data and included text, images, PDFs, personal information, and other content. Do not use this project with unlawfully obtained data, to infringe third-party rights, disclose personal information without authorization, or conduct unlawful activities.

This project is not affiliated with, authorized by, or endorsed by StarNote or its developers or operators. “StarNote” and related names, trademarks, and software rights belong to their respective owners. The project is provided as-is, without warranties, and does not constitute legal advice.

Read [DISCLAIMER_EN.md](DISCLAIMER_EN.md) for the complete disclaimer. Obtain advice from a qualified legal professional before public distribution, commercial use, or processing data belonging to others.
