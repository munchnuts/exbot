"""The Excel file behind /export. Totals are live formulas, so corrections made in Excel carry through."""
import re
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter as letter

from .model import CURRENCY, LOCAL, month_of, months_between, rule_cents
from .store import Store

KINDS = {"typed": "Typed", "recur": "Recurring", "spread": "Spread"}
TEXT, DAY, TIME, MONTH, MONEY = "@", "dd mmm yyyy", "hh:mm", "mmm yyyy", "#,##0.00"
BOLD = Font(bold=True)
FILL = PatternFill("solid", fgColor="DDEBF7")
NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _amount(title: str) -> str:
    return f"{title} ({CURRENCY})" if CURRENCY else title


def _clean(text: str) -> str:
    return NOT_XML.sub("", text)


def _text(cell, value: str) -> None:
    """Store as text even when it looks like a formula, and keep it text if the user edits the cell."""
    cell.value = _clean(value)
    cell.data_type = "s"
    cell.number_format = TEXT


def _row(ws, row: int, values: list, formats: list[str]) -> None:
    for col, (value, fmt) in enumerate(zip(values, formats, strict=True), 1):
        cell = ws.cell(row, col)
        if fmt == TEXT:
            _text(cell, value)
        else:
            cell.value, cell.number_format = value, fmt


def _header(ws, row: int, titles: list, widths: list[int]) -> None:
    for col, (title, width) in enumerate(zip(titles, widths, strict=True), 1):
        cell = ws.cell(row, col, title)
        cell.font, cell.fill = BOLD, FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[letter(col)].width = width


def _first_day(month: str) -> date:
    return date(int(month[:4]), int(month[4:]), 1)


def _transactions(ws, entries) -> None:
    _header(ws, 1, ["Date", "Time", "Category", _amount("Amount"), "Location/Item", "Remarks", "Type"],
            [13, 8, 20, 14, 30, 40, 11])
    for row, e in enumerate(entries, 2):
        x = e.expense
        _row(ws, row, [e.at.date(), e.at.time(), x.category, x.cents / 100, x.item, x.remarks, KINDS[e.kind]],
             [DAY, TIME, TEXT, MONEY, TEXT, TEXT, TEXT])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:G{ws.max_row}"


def _summary(ws, entries, months: list[str]) -> None:
    # SUMIFS ignores case, so "Car" and "car" must share a row or both rows would count both.
    names: dict[str, str] = {}
    for e in entries:
        name = _clean(e.expense.category)
        names.setdefault(name.lower(), name)
    categories = [names[key] for key in sorted(names)] or ["No expenses yet"]

    head, first, last = 3, 4, 3 + len(categories)
    total_row, total_col = last + 1, len(months) + 2
    _header(ws, head, ["Category", *map(_first_day, months), "Total"], [24] + [13] * (len(months) + 1))
    for col in range(2, total_col):
        ws.cell(head, col).number_format = MONTH

    for row, category in enumerate(categories, first):
        _text(ws.cell(row, 1), category)
        # "=" stops a leading < or > acting as an operator; ~ makes ~ * ? literal.
        match = f'"="&SUBSTITUTE(SUBSTITUTE(SUBSTITUTE($A{row},"~","~~"),"*","~*"),"?","~?")'
        for col in range(2, total_col):
            start = f"{letter(col)}${head}"
            ws.cell(row, col).value = (
                f"=SUMIFS(Transactions!$D:$D,Transactions!$C:$C,{match},"
                f'Transactions!$A:$A,">="&{start},Transactions!$A:$A,"<"&EDATE({start},1))')
        ws.cell(row, total_col).value = f"=SUM(B{row}:{letter(total_col - 1)}{row})"
    ws.cell(total_row, 1, "Total")
    for col in range(2, total_col + 1):
        ws.cell(total_row, col).value = f"=SUM({letter(col)}{first}:{letter(col)}{last})"
    for row in range(first, total_row + 1):
        for col in range(2, total_col + 1):
            ws.cell(row, col).number_format = MONEY
        ws.cell(row, total_col).font = BOLD
    for col in range(1, total_col + 1):
        ws.cell(total_row, col).font, ws.cell(total_row, col).fill = BOLD, FILL

    ws["A1"] = "Check (should be 0.00)"
    ws["A1"].font = ws["B1"].font = BOLD
    ws["B1"] = f"=ROUND(SUM(Transactions!$D:$D)-{letter(total_col)}{total_row},2)"
    ws["B1"].number_format = MONEY
    ws["C1"] = "If not zero, a Transactions row has a new category, or a date outside the months in this table."
    ws.freeze_panes = ws.cell(first, 2)


def _spreads(ws, store: Store, month: str | None) -> None:
    ws["A1"] = ("Your bank statement shows the full amount once. Transactions has the monthly shares instead. "
                "The last month can differ by a few cents so the shares add up exactly.")
    _header(ws, 3, ["Category", _amount("Full amount"), "Location/Item", "Remarks", "Start", "End",
                    "Months", _amount("Monthly share"), "Status"], [20, 14, 30, 40, 11, 11, 9, 14, 10])
    specs = [(r.spec, r.status) for r in store.rules() if r.spec.kind == "spread"
             and (month is None or r.spec.start <= month <= r.spec.end)]
    for row, (s, status) in enumerate(specs, 4):
        x = s.expense
        _row(ws, row, [x.category, x.cents / 100, x.item, x.remarks, _first_day(s.start), _first_day(s.end),
                       len(months_between(s.start, s.end)), rule_cents(s, s.start) / 100, status.capitalize()],
             [TEXT, MONEY, TEXT, TEXT, MONTH, MONTH, "0", MONEY, TEXT])
    ws.freeze_panes = "A4"


def build_workbook(store: Store, month: str | None) -> bytes:
    """xlsx bytes for one "YYYYMM" month, or for everything when month is None."""
    entries = store.entries(month)
    if month:
        months = [month]
    elif entries:
        months = months_between(month_of(entries[0].at), month_of(entries[-1].at))
    else:
        months = [month_of(datetime.now(LOCAL))]
    wb = Workbook()
    _transactions(wb.active, entries)
    wb.active.title = "Transactions"
    _summary(wb.create_sheet("Monthly summary"), entries, months)
    _spreads(wb.create_sheet("Spread payments"), store, month)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
