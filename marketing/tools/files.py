"""read_spreadsheet: read .xlsx/.csv files, e.g. downloaded price lists."""

from pathlib import Path

from langchain_core.tools import tool


def make_read_spreadsheet(root: Path):
    """Build a read_spreadsheet tool for .xlsx/.csv files under `root`."""
    root = root.resolve()

    def _rows(path: Path):
        """Yield (sheet_name, row_values). Detects Excel by content, not extension."""
        with open(path, "rb") as f:
            is_excel = f.read(2) == b"PK"  # .xlsx is a zip; sites often mislabel it .csv
        if is_excel:
            import openpyxl  # imported here so the agent still runs without it
            with open(path, "rb") as f:
                wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
                for ws in wb.worksheets:
                    for row in ws.iter_rows(values_only=True):
                        yield ws.title, ["" if c is None else str(c) for c in row]
            return
        import csv
        for encoding in ("utf-8-sig", "cp1256", "latin-1"):
            try:
                text = path.read_text(encoding=encoding)
                break
            except UnicodeDecodeError:
                continue
        for row in csv.reader(text.splitlines()):
            yield "csv", row

    @tool
    def read_spreadsheet(file_path: str, contains: str = "", max_rows: int = 60) -> str:
        """Read a spreadsheet (.xlsx or .csv), e.g. a price list from /downloads/.

        Works even when an Excel file is saved with a .csv name.

        Args:
            file_path: e.g. "/downloads/rates.csv".
            contains: optional text; return only rows containing it
                (case-insensitive), plus the first 8 rows of each sheet so you
                see the title and column headers. E.g. a country or product.
            max_rows: most rows to return per sheet.
        """
        path = (root / file_path.lstrip("/\\")).resolve()
        if root not in path.parents or not path.is_file():
            return f"Not found: {file_path}"
        needle = contains.lower()
        sheets: dict[str, list[str]] = {}
        seen: dict[str, int] = {}
        try:
            for sheet, row in _rows(path):
                i = seen.get(sheet, 0)
                seen[sheet] = i + 1
                cells = [c.replace("\n", " ").strip() for c in row]
                while cells and not cells[-1]:
                    cells.pop()  # drop empty trailing columns
                if not cells:
                    continue
                keep = i < 8 or not needle or any(needle in c.lower() for c in cells)
                out = sheets.setdefault(sheet, [])
                if keep and len(out) < max_rows:
                    out.append(" | ".join(cells))
        except Exception as exc:
            return f"Could not read {file_path}: {exc}"
        parts = [f"## Sheet: {name} ({seen[name]} rows in total)\n" + "\n".join(rows)
                 for name, rows in sheets.items()]
        return "\n\n".join(parts) or "No rows found."

    return read_spreadsheet
