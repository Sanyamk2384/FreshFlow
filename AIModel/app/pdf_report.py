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
TAGS = {
    "new": ("NEW", colors.HexColor("#1d4ed8")),
    "changed": ("CHANGED", colors.HexColor("#b45309")),
    "repeat": ("REPEAT", colors.HexColor("#6b7280")),
}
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


def tag_cell(s: dict) -> Paragraph:
    label, color = TAGS.get(s.get("tag") or "new", TAGS["new"])
    if s.get("tag") == "repeat" and s.get("repeatDays"):
        label = f"REPEAT x{s['repeatDays'] + 1}"
    return Paragraph(f'<font color="{color.hexval()}"><b>{label}</b></font>', SMALL)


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


def kpi(label: str, value: str, note: str = "") -> Table:
    cell = [Paragraph(esc(label), MUTE), Paragraph(esc(value), BIG)]
    if note:
        cell.append(Paragraph(esc(note), MUTE))
    t = Table([[cell]], colWidths=[43 * mm])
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

def suggestion_rows(items, with_tag=True):
    rows = [[Paragraph(h, CELL_HEAD) for h in (["", "What to do", "Why", "Sure?"] if with_tag else ["What to do", "Why", "Sure?"])]]
    for s in items:
        why = esc(s["reason"])
        if s.get("change"):
            why = f"<b>Changed:</b> {esc(s['change'])}. " + why
        if s.get("note"):
            why += f" <i>{esc(s['note'])}</i>"
        row = [Paragraph(f"<b>{esc(s['title'])}</b>", SMALL), Paragraph(why, SMALL), sure_cell(s)]
        rows.append(([tag_cell(s)] if with_tag else []) + row)
    return rows


def order_rows(items):
    rows = [[Paragraph(h, CELL_HEAD) for h in ("", "Product", "Order", "Usual", "Arrives", "Run-out chance", "Sure?")]]
    for s in items:
        d, e = s["details"], s["expected"]
        unit = s.get("unit") or "pcs"
        fmt = (lambda q: f"{q:.1f} kg") if unit == "kg" else (lambda q: f"{q:.0f}")
        rows.append([
            tag_cell(s),
            Paragraph(f"<b>{esc(s['productName'])}</b><br/>{esc(s.get('change') or '')}", SMALL),
            Paragraph(f"<b>{fmt(d['quantity'])}</b>", SMALL),
            Paragraph(fmt(d["usualOrder"]) if d.get("usualOrder") else "-", SMALL),
            Paragraph(as_date(d["arrives"]).strftime("%d %b"), SMALL),
            Paragraph(f"{e.get('stockoutChance', 0):.0%}", SMALL),
            sure_cell(s),
        ])
    return rows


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
    cards = [
        kpi(f"Sales on {data_day:%a %d %b}", inr(head["salesLastDay"]),
            f"usual {inr(usual)}" if usual else ""),
        kpi("Waste, last 7 days (at cost)", inr(head["waste7"]), compare(head["waste7"], head.get("wastePrev7"))),
        kpi("Likely to expire unsold", inr(head["atRisk"]),
            f"last report {inr(head['atRiskPrev'])}" if head.get("atRiskPrev") is not None else "stock on the shelf now"),
        kpi("To do today", f"{head['actions']} + {head['orders']}", "actions + orders"),
    ]
    grid = Table([cards], colWidths=[45 * mm] * 4)
    grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]))
    story.append(grid)

    if len(report["stores"]) > 1:
        story.append(Paragraph("Stores side by side", H3))
        rows = [[Paragraph(h, CELL_HEAD) for h in ("Store", "Sales last 7 days", "Waste 7 days", "At risk", "Act today", "Orders")]]
        for st in report["stores"]:
            m = st["metrics"]
            acts = len(st["sections"]["actions"])
            orders = sum(1 for s in st["sections"]["orders"] if s["type"] == "order")
            rows.append([Paragraph(f"<b>{esc(st['name'])}</b>", SMALL), Paragraph(inr(m["salesLast7"]), SMALL),
                         Paragraph(inr(m["waste7"]), SMALL), Paragraph(inr(m["atRisk"]), SMALL),
                         Paragraph(str(acts), SMALL), Paragraph(str(orders), SMALL)])
        story.append(table(rows, [52 * mm, 30 * mm, 26 * mm, 26 * mm, 22 * mm, 22 * mm]))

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

    # ---- per store: what to do
    for st in report["stores"]:
        secs = st["sections"]
        story.append(PageBreak())
        story.append(Paragraph(f"What to do today: {esc(st['name'])}", H2))
        story.append(Paragraph("Sorted by what needs doing soonest and the money at stake. NEW = first time suggested, "
                               "CHANGED = numbers changed since the last report, REPEAT = still open.", MUTE))
        if secs["data"]:
            story.append(Paragraph("First: data", H3))
            story.append(table(suggestion_rows(secs["data"], with_tag=False), [62 * mm, 103 * mm, 15 * mm]))
        acts = secs["actions"]
        if acts:
            story.append(Paragraph("Act on these batches", H3))
            story.append(table(suggestion_rows(acts[:40]), [16 * mm, 50 * mm, 99 * mm, 15 * mm]))
            if len(acts) > 40:
                story.append(Paragraph(f"... and {len(acts) - 40} more in the app.", MUTE))
        else:
            story.append(Paragraph("Act on these batches", H3))
            story.append(Paragraph("Nothing on the shelf needs action today.", BODY))
        orders = [s for s in secs["orders"] if s["type"] == "order"]
        pauses = [s for s in secs["orders"] if s["type"] == "pause_order"]
        story.append(CondPageBreak(40 * mm))
        story.append(Paragraph("Orders to place", H3))
        if orders:
            story.append(Paragraph("Quantities cover sales until the delivery after next, at a level that balances "
                                   "running out against waste for each product. If an order is already on its way, "
                                   "subtract it.", MUTE))
            story.append(table(order_rows(orders), [16 * mm, 62 * mm, 18 * mm, 18 * mm, 18 * mm, 30 * mm, 18 * mm]))
            if st["more"].get("orders"):
                story.append(Paragraph(f"... and {st['more']['orders']} smaller orders in the app.", MUTE))
        else:
            story.append(Paragraph("No orders needed today.", BODY))
        if pauses:
            story.append(Paragraph("Pause orders (more stock than needed)", H3))
            story.append(table(suggestion_rows(pauses), [16 * mm, 50 * mm, 99 * mm, 15 * mm]))
            if st["more"].get("pauses"):
                story.append(Paragraph(f"... and {st['more']['pauses']} more in the app.", MUTE))
        if secs["prices"]:
            story.append(CondPageBreak(40 * mm))
            story.append(Paragraph("Prices", H3))
            story.append(Paragraph("From how each product's sales changed at different prices. Tests are short and in "
                                   "one store; the next reports show what they taught.", MUTE))
            story.append(table(suggestion_rows(secs["prices"]), [16 * mm, 50 * mm, 99 * mm, 15 * mm]))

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
