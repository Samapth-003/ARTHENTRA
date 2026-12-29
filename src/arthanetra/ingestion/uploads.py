"""Checks applied to every uploaded file before it is parsed."""

from __future__ import annotations

import io
import zipfile

from sqlalchemy.orm import Session

from ..settings import get_settings
from .importer import TABLES, ImportReport, PackImporter, read_csv_text, read_workbook

MAX_UNPACKED = 200 * 1024 * 1024


class UploadError(ValueError):
    pass


def read_upload(filename: str, content: bytes, table: str | None = None) -> dict[str, list[dict[str, str]]]:
    limit = get_settings().max_upload_mb
    if len(content) > limit * 1024 * 1024:
        raise UploadError(f"the file is larger than {limit} MB")
    if not content:
        raise UploadError("the file is empty")
    name = filename.lower()
    if name.endswith(".xlsx"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
                    raise UploadError("the workbook unpacks to more than 200 MB")
                if any("vbaproject" in i.filename.lower() for i in archive.infolist()):
                    raise UploadError("workbooks with macros are not accepted")
        except zipfile.BadZipFile as exc:
            raise UploadError("this is not a valid .xlsx workbook") from exc
        return read_workbook(content)
    if name.endswith(".csv"):
        table = table or name.rsplit("/", 1)[-1].removesuffix(".csv")
        if table not in TABLES:
            raise UploadError(f"name the file after its table: {', '.join(f'{t}.csv' for t in TABLES)}")
        try:
            return {table: read_csv_text(content.decode("utf-8-sig"))}
        except UnicodeDecodeError as exc:
            raise UploadError("the CSV must be saved as UTF-8") from exc
    raise UploadError("only .csv and .xlsx files are accepted")


def import_upload(
    session: Session, filename: str, content: bytes, actor: str, table: str | None = None
) -> ImportReport:
    """All or nothing: one bad row rejects the file, so a half-loaded pack cannot appear."""
    savepoint = session.begin_nested()
    report = PackImporter(session, actor).run(read_upload(filename, content, table))
    if report.errors:
        savepoint.rollback()
    else:
        savepoint.commit()
    return report
