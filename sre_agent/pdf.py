"""Renders a report as a root cause analysis PDF with the sections companies usually expect."""
from __future__ import annotations

import datetime
import io
import os
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle

ZONE = ZoneInfo(os.environ.get("REPORT_TIMEZONE") or "UTC")
NAVY, BLUE, GREY, LINE, SOFT = (colors.HexColor(c) for c in ("#14233f", "#2563c9", "#56617a", "#d5dbe7", "#f3f6fb"))
WIDTH = A4[0] - 36 * mm
BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=9.5, leading=13.5, textColor=colors.HexColor("#1b2230"))
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8.5, leading=11.5)
HEAD = ParagraphStyle("head", parent=SMALL, fontName="Helvetica-Bold", textColor=colors.white)
KEY = ParagraphStyle("key", parent=SMALL, fontName="Helvetica-Bold", textColor=GREY)
H1 = ParagraphStyle("h1", parent=BODY, fontName="Helvetica-Bold", fontSize=20, leading=25, textColor=NAVY)
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=NAVY, spaceBefore=13, spaceAfter=5)
CAUSE = ParagraphStyle("cause", parent=BODY, fontName="Helvetica-Bold", fontSize=11, leading=15, textColor=NAVY)


def stamp(t) -> str:
    return datetime.datetime.fromtimestamp(t, ZONE).strftime("%d %b %Y %H:%M:%S %Z") if t else "Not yet"


def length(seconds) -> str:
    if seconds is None:
        return "Not known"
    minutes, s = divmod(round(max(0, seconds)), 60)
    hours, m = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{m} min" if m else "", f"{s} s" if s and not hours else "") if p) or "0 s"


def _p(text, style=BODY):
    # The built-in fonts cover Western characters only.
    return Paragraph(escape(str(text).encode("cp1252", "replace").decode("cp1252")).replace("\n", "<br/>"), style)


def _grid(head, rows, widths):
    t = Table([[_p(h, HEAD) for h in head]] + [[_p(c, SMALL) for c in r] for r in rows], [w * WIDTH for w in widths], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SOFT]),
                           ("LINEBELOW", (0, 0), (-1, -1), .5, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return t


def _facts(pairs):
    """Label and value pairs in two columns."""
    pairs = pairs + [("", "")] * (len(pairs) % 2)
    rows = [[_p(a, KEY), _p(b, SMALL), _p(c, KEY), _p(d, SMALL)] for (a, b), (c, d) in zip(pairs[::2], pairs[1::2], strict=True)]
    t = Table(rows, [w * WIDTH for w in (.17, .33, .17, .33)])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), .5, LINE), ("BACKGROUND", (0, 0), (0, -1), SOFT), ("BACKGROUND", (2, 0), (2, -1), SOFT),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return t


def build(r: dict) -> bytes:
    t, m = r["tickets"], r["metrics"]
    status = "SIMULATION" if r.get("simulated") else "DRAFT" if not r["resolved"] else "FOR REVIEW"
    doc_id = f"RCA-{t['incident']}"
    out = io.BytesIO()

    def page(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, A4[1] - 9 * mm, A4[0], 9 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.drawString(18 * mm, A4[1] - 6 * mm, "ROOT CAUSE ANALYSIS REPORT")
        canvas.drawRightString(A4[0] - 18 * mm, A4[1] - 6 * mm, f"{doc_id}  |  {status}")
        canvas.setFillColor(GREY)
        canvas.setFont("Helvetica", 8)
        canvas.drawString(18 * mm, 10 * mm, "Public demo copy" if r["public"] else "Internal use only")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = BaseDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                          title=f"{doc_id}: {r['title']}", author="AI SRE Agent", subject="Root cause analysis", invariant=1)
    doc.addPageTemplates(PageTemplate(frames=Frame(18 * mm, 18 * mm, WIDTH, A4[1] - 36 * mm, 0, 0, 0, 0), onPage=page))
    number = iter(range(1, 20))

    def section(title, *parts):
        head = _p(f"{next(number)}. {title}", H2)
        return [KeepTogether([head, parts[0]]), *parts[1:]]

    def bullets(items):
        return [Paragraph("&bull;&nbsp; " + _p(i).text, BODY) for i in items]

    story = [_p(r["title"], H1), _p(f"{t['service']}, {stamp(r['opened'])}", ParagraphStyle("sub", parent=BODY, textColor=GREY, spaceAfter=8))]
    if r.get("simulated"):
        story += [_p("This is a simulation. It did not happen on a real system.", CAUSE), Spacer(1, 6)]
    story.append(_facts([("Document", doc_id), ("Status", status.capitalize()), ("Incident", t["incident"]), ("Problem", t["problem"]),
                         ("Alert", t["alert"] or "None, reported by a person"), ("Priority", t["priority"]), ("Impact / urgency", f"{t['impact']} / {t['urgency']}"),
                         ("Category", t["category"]), ("Prepared by", "AI SRE Agent (automatic)"), ("Incident state", t["state"])]))
    story += section("Executive summary", _p(f"{r['title']}. {r['what_happened']} {r['impact']}"), Spacer(1, 3), _p(f"Root cause: {r['cause']}"), Spacer(1, 3), _p(r["fix"]))
    story += section("Impact and service levels", _facts([
        ("Service affected", t["service"]), ("Business impact", r["impact"]), ("Began", stamp(m["began"]) if m["began"] else "Not known exactly"),
        ("Detected", stamp(r["opened"])), ("Service restored", stamp(r["resolved"])), ("Time to detect", length(m["detect"])),
        ("Time to respond", length(m["respond"]) if m["respond"] is not None else "No action was needed or taken"),
        ("Time to restore", length(m["restore"]) if m["restore"] is not None else "Still open"),
        ("Time to acknowledge", length(m["acknowledge"]) if m["acknowledge"] is not None else "Not acknowledged"),
        ("Same problem, 30 days", f"{t['occurrences']} time{'s' if t['occurrences'] != 1 else ''}"), ("Data loss", r["data_loss"])]))
    story += section("Timeline", _grid(["Time", "Event"], [(stamp(e["time"]), e["text"]) for e in r["timeline"]], (.28, .72)))
    box = Table([[[_p(r["cause"], CAUSE), _p(f"Confidence: {r['confidence']}", SMALL)]]], [WIDTH])
    box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), SOFT), ("LINEBEFORE", (0, 0), (0, -1), 3, BLUE), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                             ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 9)]))
    story += section("Root cause", box, Spacer(1, 8), _grid(["Why?", "Answer"], [(f"{i}. {q}", a) for i, (q, a) in enumerate(r["whys"], 1)], (.36, .64)))
    if r["evidence"]:
        story += section("Evidence", _grid(["Time", "Source", "Finding"], [(stamp(e["time"]) if e["time"] else "At detection", e["source"], e["text"])
                                                                         for e in r["evidence"]], (.27, .2, .53)))
    if r["ai"]:
        story += section("Additional analysis by Claude", _p(r["ai"]["summary"]), *bullets(r["ai"]["evidence"]))
    story += section("Resolution", _p(r["fix"]), Spacer(1, 3), _p(f"Workaround: {r['workaround']}"))
    story += section("Corrective and preventive actions", _grid(["No.", "Action", "Type", "Owner", "Due"], [
        (str(i), a["text"], a["type"], "To be assigned", "To be set") for i, a in enumerate(r["actions"], 1)], (.07, .47, .16, .17, .13)))
    if r["unknown"]:
        story += section("Open questions", *bullets(r["unknown"]))
    story += section("Review and approval", _grid(["Role", "Name", "Date", "Signature"], [
        ("Service owner", "", "", ""), ("Problem manager", "", "", ""), ("Database administrator", "", "", "")], (.3, .28, .17, .25)))
    story.append(Spacer(1, 8))
    story.append(_p("Prepared automatically from monitoring data and server records. A person must confirm the root cause, "
                    "assign the actions and approve this document.", ParagraphStyle("note", parent=SMALL, textColor=GREY)))
    doc.build(story)
    return out.getvalue()
