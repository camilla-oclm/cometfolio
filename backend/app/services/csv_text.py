"""Free text in the CSV files the app writes and reads back.

A spreadsheet runs a cell that starts with one of these characters as a
formula, so a note such as =HYPERLINK(...) would act when the export is
opened. Such a cell is written behind an apostrophe, which a spreadsheet reads
as "this is text"; the importer takes that one apostrophe off again, so an
export imports back exactly as it was."""

_STARTS_A_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def write_text(text: str) -> str:
    return "'" + text if text.lstrip("'").startswith(_STARTS_A_FORMULA) else text


def read_text(text: str) -> str:
    quoted = text.startswith("'") and text.lstrip("'").startswith(_STARTS_A_FORMULA)
    return text[1:] if quoted else text
