"""使用内存样例验证读取与统计，不包含用户数据。"""

from io import BytesIO
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
from openpyxl import Workbook

from src.data_loader import DataReadError, MAX_FILE_BYTES, list_sheets, read_data
from src.profiling import summarize_fields


class DataTests(unittest.TestCase):
    @staticmethod
    def sparse_workbook(far_cell):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "稀疏表"
        sheet["A1"] = "start"
        sheet[far_cell] = 42
        workbook.create_sheet("正常表").append(["值"])
        workbook["正常表"].append([3])
        buffer = BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    def test_csv_and_profile(self):
        frame = read_data("姓名,金额\n小王,12\n小李,\n".encode("utf-8-sig"), "样例.CSV")
        self.assertEqual(frame.shape, (2, 2))
        summary = summarize_fields(frame)
        self.assertEqual(summary["字段名称"].tolist(), ["姓名", "金额"])
        self.assertEqual(summary["缺失值数量"].tolist(), [0, 1])
        self.assertEqual(summary["缺失率（%）"].tolist(), [0.0, 50.0])
        self.assertEqual(summary["数据类型"].tolist(), [str(t) for t in frame.dtypes])

    def test_encoding_and_separator(self):
        frame = read_data("城市;数量\n上海;3".encode("gb18030"), "样例.csv", encoding="gb18030", separator=";")
        self.assertEqual(frame.iloc[0, 0], "上海")

    def test_quoted_csv(self):
        frame = read_data(b'a,b\n"first,second",1\n"two\nlines",2\n', "test.csv")
        self.assertEqual(frame.shape, (2, 2))
        self.assertEqual(frame.iloc[1, 0], "two\nlines")

    def test_multiple_sheets(self):
        buffer = BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            pd.DataFrame({"数值": [1]}).to_excel(writer, sheet_name="一月", index=False)
            pd.DataFrame({"数值": [2, 3]}).to_excel(writer, sheet_name="二月", index=False)
            pd.DataFrame().to_excel(writer, sheet_name="空表", index=False)
        data = buffer.getvalue()
        self.assertEqual(list_sheets(data), ["一月", "二月", "空表"])
        self.assertEqual(read_data(data, "样例.xlsx", "二月")["数值"].tolist(), [2, 3])
        for sheet in ["空表", "不存在"]:
            with self.assertRaises(DataReadError):
                read_data(data, "样例.xlsx", sheet)

    def test_header_only(self):
        frame = read_data(b"a,b\n", "test.csv")
        self.assertEqual(frame.shape, (0, 2))
        self.assertEqual(summarize_fields(frame)["缺失率（%）"].tolist(), [0.0, 0.0])

    def test_sparse_sheet_rejected_before_pandas_and_other_sheet_works(self):
        data = self.sparse_workbook("XFD513")
        self.assertLess(len(data), 10 * 1024)
        self.assertEqual(list_sheets(data), ["稀疏表", "正常表"])
        self.assertEqual(read_data(data, "样例.xlsx", "正常表")["值"].tolist(), [3])
        with patch("src.data_loader.pd.read_excel") as read_excel:
            with self.assertRaisesRegex(DataReadError, "列数超过"):
                read_data(data, "样例.xlsx")
            read_excel.assert_not_called()

    def test_understated_dimension_does_not_hide_sparse_coordinates(self):
        original = self.sparse_workbook("XFD513")
        rewritten = BytesIO()
        with ZipFile(BytesIO(original)) as source, ZipFile(rewritten, "w", ZIP_DEFLATED) as target:
            for name in source.namelist():
                content = source.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    self.assertIn(b'<dimension ref="A1:XFD513"', content)
                    content = content.replace(b'<dimension ref="A1:XFD513"', b'<dimension ref="A1:A1"')
                target.writestr(name, content)
        with patch("src.data_loader.pd.read_excel") as read_excel:
            with self.assertRaisesRegex(DataReadError, "列数超过"):
                read_data(rewritten.getvalue(), "样例.xlsx", "稀疏表")
            read_excel.assert_not_called()

    def test_row_and_expanded_cell_limits(self):
        # ALL 是第1000列；单轴都在上限内，但跨两行的最大坐标决定展开面积。
        for coordinate, message in (("A100002", "行数超过"), ("ALL1001", "按实际坐标展开超过")):
            with self.subTest(coordinate=coordinate), patch("src.data_loader.pd.read_excel") as read_excel:
                with self.assertRaisesRegex(DataReadError, message):
                    read_data(self.sparse_workbook(coordinate), "样例.xlsx")
                read_excel.assert_not_called()

    def test_zip_sizes_checked_before_opening_workbook(self):
        data = self.sparse_workbook("A2")
        with ZipFile(BytesIO(data)) as archive:
            sizes = [member.file_size for member in archive.infolist()]
        cases = (("MAX_XLSX_MEMBER_BYTES", max(sizes) - 1, "单个 ZIP 成员"),
                 ("MAX_XLSX_UNCOMPRESSED_BYTES", sum(sizes) - 1, "总体积"))
        for limit, threshold, message in cases:
            with self.subTest(limit=limit), patch(f"src.data_loader.{limit}", threshold), \
                    patch("src.data_loader.pd.ExcelFile") as excel_file:
                with self.assertRaisesRegex(DataReadError, message):
                    list_sheets(data)
                with self.assertRaisesRegex(DataReadError, message):
                    read_data(data, "样例.xlsx", "正常表")
                excel_file.assert_not_called()

    def test_invalid_files(self):
        cases = [(b"", "a.csv"), (b" \n", "a.csv"), (b"bad", "a.xlsx"),
                 (b"a,b\n1,2,3", "a.csv"), (b"a,b\n1", "a.csv"),
                 (b'a,b\n"unclosed,2', "a.csv"), (b"\xff", "a.csv"),
                 (b"a", "a.txt"), (b"x" * (MAX_FILE_BYTES + 1), "a.csv")]
        for data, name in cases:
            with self.subTest(name=name, size=len(data)):
                with self.assertRaises(DataReadError):
                    read_data(data, name)
        with self.assertRaises(DataReadError):
            list_sheets(b"broken")


if __name__ == "__main__":
    unittest.main()
