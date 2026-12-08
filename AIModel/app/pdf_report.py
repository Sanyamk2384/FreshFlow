"""Draws a stored daily report (daily_report.py) as a PDF the owner can read in a
few minutes: the most important things first, every suggestion with its reason,
and what came of earlier suggestions. Built only from the report document, so the
PDF always matches what the app shows.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from io import BytesIO

from reportlab.graphics.charts.barcharts import HorizontalBarChart
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    CondPageBreak, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from .decisions import inr

INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#6b7280")
LINE = colors.HexColor("#e5e7eb")
SOFT = colors.HexColor("#f3f4f6")
ACCENT = colors.HexColor("#0f766e")
SURE = {"High": colors.HexColor("#15803d"), "Medium": colors.HexColor("#b45309"), "Low": colors.HexColor("#b91c1c")}
SERIES_COLORS = [colors.HexColor(c) for c in ("#0f766e", "#1d4ed8", "#b45309", "#7c3aed", "#be123c")]

base = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=base["Title"], fontName="Helvetica-Bold", fontSize=18, leading=22,
                    alignment=TA_LEFT, textColor=INK, spaceAfter=2)
H2 = ParagraphStyle("h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=13, leading=16,
                    textColor=INK, spaceBefore=10, spaceAfter=4)
H3 = ParagraphStyle("h3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=10.5, leading=13,
                    textColor=ACCENT, spaceBefore=8, spaceAfter=3)
BODY = ParagraphStyle("body", parent=base["BodyText"], fontName="Helvetica", fontSize=9, leading=12, textColor=INK)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=7.8, leading=10, textColor=INK)
MUTE = ParagraphStyle("mute", parent=BODY, fontSize=8, leading=10.5, textColor=MUTED)
LEAD = ParagraphStyle("lead", parent=BODY, fontSize=11, leading=15)
BIG = ParagraphStyle("big", parent=BODY, fontName="Helvetica-Bold", fontSize=15, leading=18)
CELL_HEAD = ParagraphStyle("cellhead", parent=SMALL, fontName="Helvetica-Bold", textColor=MUTED)


def esc(text) -> str:
    return (str(text) if text is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def as_date(value) -> date:
    if isinstance(value, datetime):
        return (value.astimezone(timezone.utc) if value.tzinfo else value).date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def sure_cell(s: dict) -> Paragraph:
    c = SURE.get(s.get("confidence"), MUTED)
    return Paragraph(f'<font color="{c.hexval()}"><b>{esc(s.get("confidence"))}</b></font>', SMALL)


def table(rows, widths, head=True) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1 if head else 0)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
    ]
    if head:
        style += [("BACKGROUND", (0, 0), (-1, 0), SOFT)]
    t.setStyle(TableStyle(style))
    return t


def kpi(label: str, value: str, note: str = "", width: float = 43 * mm) -> Table:
    cell = [Paragraph(esc(label), MUTE), Paragraph(esc(value), BIG)]
    if note:
        cell.append(Paragraph(esc(note), MUTE))
    t = Table([[cell]], colWidths=[width])
    t.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def compare(now: float, before: float | None, lower_is_better: bool = True) -> str:
    if not before:
        return ""
    diff = (now - before) / before
    word = "down" if diff < 0 else "up"
    return f"{word} {abs(diff):.0%} on the week before"


# ------------------------------------------------------------------ sections

def step_rows(items):
    rows = [[Paragraph(h, CELL_HEAD) for h in ("What to do", "Why")]]
    for s in items:
        rows.append([Paragraph(f"<b>{esc(s['title'])}</b>", SMALL), Paragraph(esc(s["reason"]), SMALL)])
    return rows


COLUMNS = [("product", "Product", 42), ("sku", "SKU", 17), ("batch", "Batch", 36), ("quantity", "Qty", 17),
           ("when", None, 17), ("action", "Action", 45)]
TICK = 6 * mm


def when_text(value) -> str:
    if not value:
        return ""
    try:
        return as_date(value).strftime("%d %b")
    except ValueError:
        return str(value)


def list_table(t: dict) -> Table:
    """One of the report's lists as a plain table, with a box to tick on paper.
    Columns with nothing in them are left out."""
    rows = [(s, r) for s in t["items"] for r in s["rows"]]
    cols = [c for c in COLUMNS if any(r.get(c[0]) for _, r in rows)]
    scale = (180 * mm - TICK) / sum(w for _, _, w in cols)
    head = [Paragraph(esc(h or t["when"]), CELL_HEAD) for _, h, _ in cols] + [Paragraph("", CELL_HEAD)]
    body = []
    for s, r in rows:
        cells = []
        for key, _, _ in cols:
            v = when_text(r.get(key)) if key == "when" else esc(r.get(key) or "")
            cells.append(Paragraph(f"<b>{v}</b>" if key == "product" else v, SMALL))
        mark = {"done": "done", "skipped": "skip"}.get(s.get("userStatus"), "")
        cells.append(Paragraph(mark, MUTE) if mark else tick_box())
        body.append(cells)
    return table([head] + body, [w * scale for _, _, w in cols] + [TICK])


def tick_box() -> Table:
    """A small empty square to tick on paper."""
    box = Table([[""]], colWidths=[3.2 * mm], rowHeights=[3.2 * mm])
    box.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, MUTED)]))
    return box


def short_inr(v: float) -> str:
    """Rs 5.3 lakh / Rs 48k: fits a small box."""
    if v >= 1e5:
        return f"Rs {v / 1e5:.1f} lakh"
    if v >= 1e3:
        return f"Rs {v / 1e3:.0f}k"
    return inr(v)


def count_of(report, key) -> int:
    return sum(t["count"] for st in report["stores"] for t in st.get("tables", []) if t["key"] == key)


def daily_chart(charts) -> Drawing | None:
    data = charts.get("dailyRevenue") or {}
    series = data.get("series") or []
    if not series or not data.get("dates"):
        return None
    w, h = 180 * mm, 55 * mm
    d = Drawing(w, h)
    lp = LinePlot()
    lp.x, lp.y, lp.width, lp.height = 30, 18, w - 45, h - 32
    lp.data = [[(i, v) for i, v in enumerate(s["values"])] for s in series]
    for i, _ in enumerate(series):
        lp.lines[i].strokeColor = SERIES_COLORS[i % len(SERIES_COLORS)]
        lp.lines[i].strokeWidth = 1.4
    lp.xValueAxis.valueMin, lp.xValueAxis.valueMax = 0, len(data["dates"]) - 1
    lp.xValueAxis.valueSteps = list(range(0, len(data["dates"]), 7))
    lp.xValueAxis.labelTextFormat = lambda v: as_date(data["dates"][int(v)]).strftime("%d %b")
    lp.xValueAxis.labels.fontSize = 6.5
    lp.yValueAxis.labels.fontSize = 6.5
    lp.yValueAxis.labelTextFormat = lambda v: f"{v / 1000:.0f}k"
    lp.yValueAxis.valueMin = 0
    lp.yValueAxis.strokeColor = LINE
    lp.xValueAxis.strokeColor = LINE
    d.add(lp)
    for i, s in enumerate(series):
        d.add(String(30 + i * 60 * mm, h - 8, s["name"], fontSize=7, fillColor=SERIES_COLORS[i % len(SERIES_COLORS)]))
    return d


def category_chart(charts) -> Drawing | None:
    cats = (charts.get("categories") or [])[:10]
    if not cats:
        return None
    w, h = 180 * mm, (12 + 7 * len(cats)) * mm
    d = Drawing(w, h)
    bc = HorizontalBarChart()
    bc.x, bc.y, bc.width, bc.height = 95, 12, w - 120, h - 22
    cats = list(reversed(cats))
    bc.data = [[c["prev28"] for c in cats], [c["last28"] for c in cats]]
    bc.categoryAxis.categoryNames = [c["category"] for c in cats]
    bc.categoryAxis.labels.fontSize = 7
    bc.valueAxis.labels.fontSize = 6.5
    bc.valueAxis.labelTextFormat = lambda v: f"{v / 1000:.0f}k"
    bc.valueAxis.valueMin = 0
    bc.bars[0].fillColor = colors.HexColor("#cbd5e1")
    bc.bars[1].fillColor = ACCENT
    bc.bars.strokeColor = None
    bc.barSpacing = 1
    bc.groupSpacing = 4
    d.add(bc)
    d.add(String(95, h - 6, "Last 4 weeks", fontSize=7, fillColor=ACCENT))
    d.add(String(160, h - 6, "4 weeks before", fontSize=7, fillColor=colors.HexColor("#64748b")))
    return d


# ------------------------------------------------------------------ document

def render(report: dict, owner_name: str | None = None) -> bytes:
    buf = BytesIO()
    report_day = as_date(report["reportDate"])
    data_day = as_date(report["dataThrough"])
    title_scope = report["stores"][0]["name"] if len(report["stores"]) == 1 else f"All stores ({len(report['stores'])})"

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(15 * mm, 9 * mm, f"FreshFlow daily report - {title_scope} - {report_day:%d %b %Y}. "
                                           "Suggestions only: nothing is changed in your store automatically.")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=16 * mm, title=f"FreshFlow daily report {report_day}", author="FreshFlow")
    story = []
    head = report["headline"]

    # ---- page 1: at a glance
    story.append(Paragraph(f"Daily report: {esc(title_scope)}", H1))
    sub = f"{report_day:%A %d %B %Y}"
    if owner_name:
        sub += f" - {esc(owner_name)}"
    sub += f" - sales data up to {data_day:%d %b}"
    story.append(Paragraph(sub, MUTE))
    story.append(Spacer(1, 6))
    story.append(Paragraph(esc(head["text"]), LEAD))
    story.append(Spacer(1, 8))
    usual = head.get("usualForThatDay")
    w = 29.5 * mm
    cards = [
        kpi(f"Sales {data_day:%a %d %b}", short_inr(head["salesLastDay"]), f"usual {short_inr(usual)}" if usual else "", w),
        kpi("Remove", str(count_of(report, "remove")), "expired", w),
        kpi("Discount or sell first", str(count_of(report, "discount")), "batches", w),
        kpi("Donate or move", str(count_of(report, "donate")), "items", w),
        kpi("Restock", str(count_of(report, "restock")), "products", w),
        kpi("Promotions", str(count_of(report, "promotions")), "to try or stop", w),
    ]
    grid = Table([cards], colWidths=[30 * mm] * 6)
    grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    story.append(grid)

    if len(report["stores"]) > 1:
        story.append(Paragraph("Stores side by side", H3))
        rows = [[Paragraph(h, CELL_HEAD) for h in ("Store", "Sales last 7 days", "Remove", "Discount", "Donate / move", "Restock")]]
        for st in report["stores"]:
            n = {t["key"]: t["count"] for t in st.get("tables", [])}
            rows.append([Paragraph(f"<b>{esc(st['name'])}</b>", SMALL), Paragraph(inr(st["metrics"]["salesLast7"]), SMALL)]
                        + [Paragraph(str(n.get(k, 0)), SMALL) for k in ("remove", "discount", "donate", "restock")])
        story.append(table(rows, [52 * mm, 32 * mm, 24 * mm, 24 * mm, 24 * mm, 24 * mm]))

    if report.get("changes"):
        story.append(Paragraph("What changed", H3))
        for c in report["changes"][:8]:
            story.append(Paragraph(f"- {esc(c['text'])}", BODY))

    out = report.get("outcomes") or {}
    if out.get("checked"):
        story.append(Paragraph("Earlier suggestions, checked", H3))
        line = (f"{out['checked']} checked: {out['followed']} followed, {out['skipped']} not followed. "
                f"Followed suggestions saved about {inr(out['saved'])}")
        if out.get("missed"):
            line += f"; not following cost about {inr(out['missed'])}"
        story.append(Paragraph(line + ". Details on the last pages.", BODY))

    # ---- per store: the lists
    for st in report["stores"]:
        story.append(PageBreak())
        story.append(Paragraph(f"What to do today: {esc(st['name'])}", H2))
        if st.get("dataSteps"):
            story.append(Paragraph("Before you start", H3))
            story.append(table(step_rows(st["dataSteps"]), [62 * mm, 118 * mm]))
        shown = 0
        for t in st.get("tables", []):
            if not t["count"]:
                continue
            shown += 1
            story.append(CondPageBreak(35 * mm))
            story.append(Paragraph(f"{esc(t['title'])} ({t['count']})", H3))
            story.append(Paragraph(esc(t["about"]), MUTE))
            story.append(Spacer(1, 3))
            story.append(list_table(t))
        if not shown:
            story.append(Paragraph("Nothing to do in this store today.", BODY))

    # ---- results and accuracy
    story.append(PageBreak())
    story.append(Paragraph("How earlier suggestions turned out", H2))
    if out.get("items"):
        rows = [[Paragraph(h, CELL_HEAD) for h in ("Suggested", "Suggestion", "What happened", "Followed?")]]
        for i in out["items"]:
            followed = {True: "Yes", False: "No", None: "-"}[i.get("followed")]
            rows.append([Paragraph(as_date(i["suggestedOn"]).strftime("%d %b"), SMALL),
                         Paragraph(esc(i["title"]), SMALL), Paragraph(esc(i["text"]), SMALL),
                         Paragraph(f"<b>{followed}</b>", SMALL)])
        story.append(table(rows, [18 * mm, 62 * mm, 82 * mm, 18 * mm]))
    else:
        story.append(Paragraph("Nothing to check yet: suggestions are checked once the sales data covers their "
                               "time (for a discount, until the batch's expiry). Mark suggestions Done or Skipped in "
                               "the app to help.", BODY))
    acc = report.get("accuracy")
    story.append(Paragraph("Forecast check", H3))
    if acc and acc.get("stores"):
        for r in acc["stores"]:
            err = r.get("error")
            story.append(Paragraph(f"{esc(r['name'])}: the week from {as_date(r['from']):%d %b} was forecast at "
                                   f"{inr(r['forecast'])} and sold {inr(r['actual'])}"
                                   + (f" ({err:+.0%})." if err is not None else "."), BODY))
    model = report.get("model") or {}
    bt = (model.get("backtest") or {}).get("model") or {}
    if bt.get("weeklyWape") is not None:
        story.append(Paragraph(f"On the last 4 weeks (hidden from the model), weekly sales per product were off by "
                               f"{bt['weeklyWape']:.0%} on average, overall bias {bt.get('bias', 0):+.0%}. "
                               f"Discount response learned from sales for {model.get('productsWithLearnedDiscountResponse', 0)} "
                               f"of {model.get('products', 0)} products.", BODY))
    levels = (report.get("dataLevels") or {}).get("levels") or {}
    if levels:
        story.append(Paragraph(f"Data per product and store: {levels.get('enough', 0)} with enough history, "
                               f"{levels.get('some', 0)} with some, {levels.get('little', 0)} with little.", BODY))
    if report.get("resolved"):
        story.append(Paragraph("No longer needed since the last report", H3))
        for r in report["resolved"][:12]:
            mark = f" (you marked it {r['userStatus']})" if r.get("userStatus") else ""
            story.append(Paragraph(f"- {esc(r['title'])}{esc(mark)}", BODY))

    charts = report.get("charts") or {}
    c1, c2 = daily_chart(charts), category_chart(charts)
    if c1 or c2:
        story.append(CondPageBreak(90 * mm))
        story.append(Paragraph("Sales", H2))
        if c1:
            story.append(KeepTogether([Paragraph("Sales per day, last 4 weeks", H3), c1]))
        if c2:
            story.append(KeepTogether([Paragraph("Sales by category", H3), c2]))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
