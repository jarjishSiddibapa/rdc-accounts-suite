"""Every report's columns are fitted to what its cells show (Excel's AutoFit, without Excel)."""
import io

import openpyxl
from openpyxl.styles import Alignment, Font

from app.services.xlsx_autofit import MAX_WIDTH, MIN_WIDTH, autofit_xlsx
from app.services.xlsx_formula_cache import inject_cached_values


def _widths(path, sheet=0):
    ws = openpyxl.load_workbook(path).worksheets[sheet]
    return {letter: dim.width for letter, dim in ws.column_dimensions.items()}


def _save(tmp_path, rows, **widths):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    for letter, width in widths.items():
        wb.active.column_dimensions[letter].width = width
    path = tmp_path / "r.xlsx"
    wb.save(path)
    return path


def test_a_column_is_as_wide_as_its_longest_value(tmp_path):
    path = _save(tmp_path, [["Code", "Customer"], [1, "A very long customer name indeed, private limited"]],
                 A=60, B=60)
    autofit_xlsx(path)
    got = _widths(path)
    assert got["A"] == MIN_WIDTH
    assert 40 < got["B"] < MAX_WIDTH


def test_a_formula_is_measured_by_its_result_not_its_text(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Month", "Count"])
    ws.append(["Aug-26", '=COUNTIFS($A$2:$A$100,A2,$A$2:$A$100,A2,$A$2:$A$100,A2,$A$2:$A$100,A2)'])
    path = tmp_path / "f.xlsx"
    cached = {ws.title: {"B2": 1}}
    wb.save(path)
    inject_cached_values(str(path), cached)
    autofit_xlsx(path)
    assert _widths(path)["B"] < 14
    assert openpyxl.load_workbook(path).active["B2"].value.startswith("=COUNTIFS")     # untouched
    assert openpyxl.load_workbook(path, data_only=True).active["B2"].value == 1


def test_numbers_are_measured_as_their_format_shows_them(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([123456789.5, 123456789.5])
    ws["A2"].number_format = "0"
    ws["B2"].number_format = '[>=10000000]##\\,##\\,##\\,##0.00;[>=100000]##\\,##\\,##0.00;##,##0.00'
    path = tmp_path / "n.xlsx"
    wb.save(path)
    autofit_xlsx(path)
    got = _widths(path)
    assert got["B"] > got["A"] >= MIN_WIDTH


def test_titles_merged_cells_spacers_and_hidden_columns_are_left_alone(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "A long title line that simply runs across the columns beside it"
    ws["B2"], ws["C2"] = "Name", "Note"
    ws["B3"], ws["C3"] = "x", "y"
    ws["B4"] = "A merged heading that is far wider than the two columns it covers"
    ws.merge_cells("B4:C4")
    ws.column_dimensions["A"].width = 2
    ws.column_dimensions["C"].width = 33
    ws.column_dimensions["C"].hidden = True
    path = tmp_path / "t.xlsx"
    wb.save(path)
    autofit_xlsx(path)
    after = openpyxl.load_workbook(path).active
    assert after.column_dimensions["A"].width == 2
    assert after.column_dimensions["B"].width == MIN_WIDTH
    assert after.column_dimensions["C"].hidden and after.column_dimensions["C"].width == 33


def test_long_text_is_capped_and_wrapped_text_is_not_stretched(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["k", "v", "w"])
    ws.append([1, "word " * 80, "word " * 80])
    ws["C2"].alignment = Alignment(wrap_text=True)
    ws["A1"].font = Font(bold=True)
    path = tmp_path / "w.xlsx"
    wb.save(path)
    autofit_xlsx(path)
    got = _widths(path)
    assert got["B"] == MAX_WIDTH and got["C"] < 40


def test_a_named_sheet_can_be_left_as_designed_and_a_buffer_works(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "Dashboard"
    wb.create_sheet("Lines")
    for ws in wb.worksheets:
        ws.append(["a", "b"])
        ws.column_dimensions["A"].width = 50
    buffer = io.BytesIO()
    wb.save(buffer)
    autofit_xlsx(buffer, skip=("Dashboard",))
    out = openpyxl.load_workbook(io.BytesIO(buffer.getvalue()))
    assert out["Dashboard"].column_dimensions["A"].width == 50
    assert out["Lines"].column_dimensions["A"].width == MIN_WIDTH


def test_cells_written_as_the_converter_writes_them_are_measured(tmp_path):
    from app.services.erp_converter import xlsx_writer

    writer = xlsx_writer.DirectXlsxWriter()
    writer.write_blocks([xlsx_writer.TextBlock("A & B <C> " * 3, {}, False, False, False)])
    path = tmp_path / "c.xlsx"
    writer.finalize(path)
    assert 25 < _widths(path)["A"] < 40                 # '&' and '<' count as one character each


def test_numbers_of_one_shape_are_measured_alike_and_zero_is_not_confused(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    for value in (0, 5, 9, 1234567.25):
        ws.append([value, value])
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.number_format = '#,##0.00;-#,##0.00;"-"'
    path = tmp_path / "z.xlsx"
    wb.save(path)
    autofit_xlsx(path)
    assert _widths(path)["A"] > 11                       # 1,234,567.25, not the dash of the zero above it


def test_a_file_that_cannot_be_read_is_left_as_it_was(tmp_path):
    path = tmp_path / "bad.xlsx"
    path.write_bytes(b"not a workbook")
    autofit_xlsx(path)
    assert path.read_bytes() == b"not a workbook"
    assert list(tmp_path.iterdir()) == [path]
