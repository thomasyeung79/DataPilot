"""读取用户文件；只在内存中处理数据，不访问网络或保存上传文件。"""

import csv
from io import BytesIO, StringIO
from pathlib import Path
import re
from xml.parsers import expat
from zipfile import ZipFile

import pandas as pd
from openpyxl.utils.cell import coordinate_to_tuple

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_XLSX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_XLSX_ROWS = 100_001  # 含一行表头
MAX_XLSX_COLUMNS = 1_024
MAX_XLSX_CELLS = 1_000_000

_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CELL_REFERENCE = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")


class DataReadError(ValueError):
    """可直接显示给用户的文件读取错误。"""


def _validate_xlsx_archive(data: bytes) -> None:
    """在打开工作簿前检查所有成员，包括共享字符串、样式及未选工作表。"""
    total = 0
    with ZipFile(BytesIO(data)) as archive:
        for member in archive.infolist():
            if member.file_size > MAX_XLSX_MEMBER_BYTES:
                raise DataReadError("XLSX 单个 ZIP 成员解压后体积超过上限，请精简或拆分工作簿。")
            total += member.file_size
            if total > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise DataReadError("XLSX ZIP 成员解压后总体积超过上限，请精简或拆分工作簿。")


def _preflight_worksheet(sheet) -> None:
    """流式读取坐标，不按 dimension 或空白间距创建 Python 单元格。"""
    depth = row_depth = row = column = widest = 0
    invalid = "XLSX 工作表的行或单元格坐标无效，请重新保存工作簿。"

    def check_limits():
        if row > MAX_XLSX_ROWS:
            raise DataReadError(f"XLSX 工作表行数超过 {MAX_XLSX_ROWS:,}（含表头），请拆分后上传。")
        if widest > MAX_XLSX_COLUMNS:
            raise DataReadError(f"XLSX 工作表列数超过 {MAX_XLSX_COLUMNS:,}，请删除远端列或拆分后上传。")
        if row * widest > MAX_XLSX_CELLS:
            raise DataReadError(f"XLSX 工作表按实际坐标展开超过 {MAX_XLSX_CELLS:,} 个单元格，请删除远端单元格或拆分后上传。")

    def start(tag, attrs):
        nonlocal depth, row_depth, row, column, widest
        depth += 1
        if tag == _SHEET_NS + "row":
            reference = attrs.get("r")
            if reference is not None and not re.fullmatch(r"[1-9][0-9]{0,6}", reference):
                raise DataReadError(invalid)
            next_row = int(reference) if reference is not None else row + 1
            if row_depth or next_row <= row:
                raise DataReadError(invalid)
            row, column, row_depth = next_row, 0, depth
            check_limits()
        elif row_depth and depth == row_depth + 1:
            if tag != _SHEET_NS + "c":
                raise DataReadError(invalid)
            reference = attrs.get("r")
            if reference:
                if not _CELL_REFERENCE.fullmatch(reference):
                    raise DataReadError(invalid)
                cell_row, next_column = coordinate_to_tuple(reference)
                if cell_row != row or next_column <= column:
                    raise DataReadError(invalid)
            else:
                next_column = column + 1
            column = next_column
            widest = max(widest, column)
            check_limits()

    def end(tag):
        nonlocal depth, row_depth
        if depth == row_depth:
            row_depth = 0
        depth -= 1

    def reject_doctype(*_):
        raise DataReadError("XLSX 工作表包含不支持的 XML 文档类型声明。")

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = reject_doctype
    # 由 openpyxl 解析工作簿关系以定位实际选中的 XML；直接读源流，不迭代 sheet.rows。
    with sheet._get_source() as source:
        while chunk := source.read(64 * 1024):
            parser.Parse(chunk, False)
        parser.Parse(b"", True)


def validate_file(data: bytes, filename: str) -> str:
    """校验文件大小和后缀，返回规范化后缀。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".csv", ".xlsx"}:
        raise DataReadError("仅支持 CSV 和 XLSX 文件，请检查文件格式。")
    if not data:
        raise DataReadError("文件为空，请上传包含数据的文件。")
    if len(data) > MAX_FILE_BYTES:
        raise DataReadError("文件超过 20 MB，请拆分后上传。")
    return suffix


def list_sheets(data: bytes) -> list[str]:
    """读取工作表名称，并及时关闭工作簿。"""
    validate_file(data, "工作簿.xlsx")
    try:
        _validate_xlsx_archive(data)
        with pd.ExcelFile(BytesIO(data), engine="openpyxl") as workbook:
            names = workbook.sheet_names
        if not names:
            raise DataReadError("Excel 文件中没有可读取的工作表。")
        return names
    except DataReadError:
        raise
    except Exception as exc:
        raise DataReadError("无法读取 Excel 工作簿，请确认文件未损坏、未加密且为 XLSX 格式。") from exc


def read_data(
    data: bytes,
    filename: str,
    sheet_name: str | None = None,
    encoding: str = "utf-8-sig",
    separator: str = ",",
) -> pd.DataFrame:
    """首行作为字段名读取；不跳过格式错误的数据行。"""
    suffix = validate_file(data, filename)
    try:
        if suffix == ".csv":
            text = data.decode(encoding)
            if not text.strip():
                raise DataReadError("文件没有可读取的内容。")
            # 先校验字段数量，避免 Pandas 将多余字段当作索引或截断。
            records = csv.reader(StringIO(text), delimiter=separator, strict=True)
            width = None
            for record in records:
                if not record or (len(record) == 1 and not record[0].strip()):
                    continue
                if width is None:
                    width = len(record)
                elif len(record) != width:
                    raise DataReadError(f"CSV 第 {records.line_num} 行字段数量与表头不一致，请检查分隔符和引号。")
            frame = pd.read_csv(StringIO(text), sep=separator, on_bad_lines="error", index_col=False)
        else:
            _validate_xlsx_archive(data)
            with pd.ExcelFile(BytesIO(data), engine="openpyxl") as workbook:
                selected = sheet_name if sheet_name is not None else workbook.sheet_names[0]
                if selected not in workbook.sheet_names:
                    raise DataReadError("找不到所选 Excel 工作表，请重新选择。")
                _preflight_worksheet(workbook.book[selected])
                frame = pd.read_excel(workbook, sheet_name=selected)
    except DataReadError:
        raise
    except UnicodeDecodeError as exc:
        raise DataReadError("CSV 编码不匹配，请切换编码后重试。") from exc
    except pd.errors.EmptyDataError as exc:
        raise DataReadError("文件或工作表为空，没有可读取的字段。") from exc
    except (pd.errors.ParserError, csv.Error) as exc:
        raise DataReadError("CSV 格式错误，请检查分隔符、引号及每行字段数量。") from exc
    except Exception as exc:
        raise DataReadError("读取失败，请检查文件是否损坏、加密，或工作表是否存在。") from exc
    if len(frame.columns) == 0:
        raise DataReadError("文件或工作表为空，没有可读取的字段。")
    return frame
