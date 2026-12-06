"""PDF receipts and statements (ReportLab, no system dependencies)."""

import io
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.db.models import User
from app.services.statement_service import Statement
from app.services.transaction_service import Txn

BRAND = colors.HexColor("#0F766E")
_styles = getSampleStyleSheet()
# ReportLab's built-in fonts have no naira sign; spell the currency code out instead.
_SYMBOLS = {"₦": "NGN ", "₵": "GHS ", "£": "GBP ", "€": "EUR ", "¥": "JPY "}


def _ascii(text: str) -> str:
    for symbol, code in _SYMBOLS.items():
        text = text.replace(symbol, code)
    return text


def _table(rows: list[list[str]], widths: list[float], header: bool = True) -> Table:
    table = Table([[_ascii(str(c)) for c in row] for row in rows], colWidths=widths, repeatRows=1 if header else 0)
    style = [("FONTSIZE", (0, 0), (-1, -1), 8.5), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#D4D4D8")),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4)]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                  ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold")]
    table.setStyle(TableStyle(style))
    return table


def _doc(buffer: io.BytesIO, title: str) -> SimpleDocTemplate:
    return SimpleDocTemplate(buffer, pagesize=A4, title=title, author="PaySplit", leftMargin=16 * mm,
                             rightMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm)


def receipt(user: User, t: Txn, receipt_number: str) -> bytes:
    tz = ZoneInfo(user.timezone)
    buffer = io.BytesIO()
    rows = [["Receipt number", receipt_number],
            ["Customer", f"{user.first_name} {user.last_name}"],
            ["Type", t.type.replace("_", " ").capitalize()],
            ["Description", t.description],
            ["Amount", t.amount.format()],
            ["Fee", t.fee.format()],
            ["Status", t.status],
            ["From", t.source.name],
            ["To", t.destination.name],
            ["Reference", t.reference]]
    if t.provider_reference:
        rows.append(["Provider reference", t.provider_reference])
    if t.rule_name:
        rows.append(["Split rule", t.rule_name])
    if t.split_reference:
        rows.append(["Split", t.split_reference])
    if t.failure_reason:
        rows.append(["Failure reason", t.failure_reason])
    rows.append(["Date", t.created_at.astimezone(tz).strftime("%d %b %Y, %H:%M %Z")])
    if t.completed_at and t.completed_at != t.created_at:
        rows.append(["Completed", t.completed_at.astimezone(tz).strftime("%d %b %Y, %H:%M %Z")])
    _doc(buffer, f"Receipt {receipt_number}").build([
        Paragraph("<font color='#0F766E'><b>PaySplit</b></font> transaction receipt", _styles["Title"]),
        Spacer(1, 6 * mm),
        _table(rows, [45 * mm, 120 * mm], header=False),
        Spacer(1, 8 * mm),
        Paragraph("This receipt is generated from PaySplit's ledger. Test-mode transactions move no real money.",
                  _styles["Italic"]),
    ])
    return buffer.getvalue()


def statement(s: Statement) -> bytes:
    tz = ZoneInfo(s.user.timezone)
    buffer = io.BytesIO()
    story = [
        Paragraph("<font color='#0F766E'><b>PaySplit</b></font> account statement", _styles["Title"]),
        Paragraph(f"{s.user.first_name} {s.user.last_name} &middot; {s.start:%d %b %Y} to {s.end:%d %b %Y} "
                  f"&middot; {s.currency} &middot; generated {s.generated_at:%d %b %Y %H:%M}", _styles["Normal"]),
        Spacer(1, 5 * mm),
        _table([["Account", "Opening", "Credits", "Debits", "Closing"]]
               + [[x.name, s.money(x.opening), s.money(x.credits), s.money(x.debits), s.money(x.closing)]
                  for x in s.sections], [50 * mm, 29 * mm, 29 * mm, 29 * mm, 29 * mm]),
    ]
    for section in s.sections:
        story += [Spacer(1, 6 * mm), Paragraph(f"<b>{section.name}</b>", _styles["Heading3"])]
        rows = [["Date", "Description", "Credit", "Debit", "Balance"],
                ["", "Opening balance", "", "", s.money(section.opening)]]
        rows += [[line.at.astimezone(tz).strftime("%d %b %H:%M"), line.description,
                  s.money(line.credit) if line.credit else "", s.money(line.debit) if line.debit else "",
                  s.money(line.balance)] for line in section.lines]
        rows.append(["", "Closing balance", s.money(section.credits), s.money(section.debits),
                     s.money(section.closing)])
        story.append(_table(rows, [24 * mm, 64 * mm, 26 * mm, 26 * mm, 26 * mm]))
    _doc(buffer, "PaySplit statement").build(story)
    return buffer.getvalue()
