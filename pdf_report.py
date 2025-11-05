# buchhaltung_app/pdf_report.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, List, Optional, Tuple

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    PageBreak,
    Flowable,
)
from reportlab.platypus.tableofcontents import TableOfContents

from reportlab.lib import colors

from processing import format_euro

# Optional: robustes Parsen deutsch formatierter Zahlen-Serien
try:
    from processing import parse_german_number_series as _parse_de_series
except Exception:
    def _parse_de_series(s: pd.Series) -> pd.Series:
        s = s.astype(str)
        s = s.str.replace("\u00A0", "", regex=False).str.replace(" ", "", regex=False)
        s = s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
        return pd.to_numeric(s, errors="coerce")

# ---------- Schriften (Calibri wenn da, sonst Helvetica) ----------
_BASE_FONT = "Helvetica"
try:
    pdfmetrics.registerFont(TTFont("Calibri", "Calibri.ttf"))
    pdfmetrics.registerFont(TTFont("Calibri-Bold", "Calibri Bold.ttf"))
    _BASE_FONT = "Calibri"
except Exception:
    _BASE_FONT = "Helvetica"


# ---------- Canvas mit Seitenzahlen "Seite X / Y" ----------
class _NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_number(page_count)
            super().showPage()
        super().save()

    def _draw_page_number(self, page_count: int):
        txt = f"Seite {self._pageNumber} / {page_count}"
        self.setFont(_BASE_FONT, 9)
        w = self.stringWidth(txt, _BASE_FONT, 9)
        self.drawString(self._pagesize[0] - 12 * mm - w, 10 * mm, txt)


# ---------- Seitenkopf ----------
def _on_page(c: canvas.Canvas, doc: "._DocWithTOC", title: str):
    y = doc.height + doc.topMargin + 6
   # --- Datum (links) ---
    c.setFont(_BASE_FONT, 9)
    date_txt = datetime.today().strftime("%d.%m.%Y")
    c.drawString(12 * mm, y, date_txt)

    # --- Firma (rechts) ---
    company_txt = "Kontosalden - Ingenieurbüro Dr. Schiebl GmbH Kontoauszug aus Lexoffce"
    w_company = c.stringWidth(company_txt, _BASE_FONT, 9)
    c.drawString(doc.leftMargin + doc.width - w_company, y, company_txt)


# ---------- DocTemplate sammelt TOC + Bookmarks ----------
class _DocWithTOC(BaseDocTemplate):
    def afterFlowable(self, flowable: Flowable) -> None:
        if getattr(flowable, "_is_konto_heading", False):
            title = flowable.getPlainText()
            level = getattr(flowable, "outlineLevel", 0)
            dest = getattr(flowable, "_bookmarkName", None)
            if dest:
                self.canv.bookmarkPage(dest)
                self.canv.addOutlineEntry(title, dest, level=level, closed=False)
            self.notify("TOCEntry", (level, title, self.page, dest))


# ---------- Konfiguration ----------
@dataclass
class PDFReportConfig:
    title: str = "Konto Auswertung"
    pagesize: tuple = A4
    left_margin_mm: float = 12
    right_margin_mm: float = 12
    top_margin_mm: float = 16
    bottom_margin_mm: float = 15
    base_font: str = _BASE_FONT
    body_size: int = 6
    small_size: int = 5
    h1_size: int = 16
    h2_size: int = 12


# ---------- Hauptklasse ----------
class PDFReport:
    """
    - Seitenkopf + Seite X / Y
    - TOC + klickbare Bookmarks
    - Mehrzeilige Zellen via Paragraph (kein hartes Abschneiden)
    - Robuste Summenbildung aus String-/Numeric-Spalten
    """

    def __init__(self, config: Optional[PDFReportConfig] = None):
        self.cfg = config or PDFReportConfig()
        self.story: List[Flowable] = []
        self.toc = TableOfContents()
        self.toc.useHyperlinks = True

        styles = getSampleStyleSheet()
        self.style_body = ParagraphStyle(
            "Body",
            parent=styles["BodyText"],
            fontName=self.cfg.base_font,
            fontSize=self.cfg.body_size,
            leading=self.cfg.body_size,
            spaceAfter=2,
        )
        self.style_small = ParagraphStyle(
            "BodySmall",
            parent=self.style_body,
            fontSize=self.cfg.small_size,
            leading=self.cfg.small_size + 2,
        )
        self.style_h1 = ParagraphStyle(
            "H1",
            parent=styles["Heading1"],
            fontName=self.cfg.base_font,
            fontSize=self.cfg.h1_size,
            leading=self.cfg.h1_size + 2,
            spaceAfter=10,
        )
        self.style_h2 = ParagraphStyle(
            "H2",
            parent=styles["Heading2"],
            fontName=self.cfg.base_font,
            fontSize=self.cfg.h2_size,
            leading=self.cfg.h2_size + 2,
            spaceBefore=10,
            spaceAfter=6,
        )
        self.toc.levelStyles = [
            ParagraphStyle(
                "TOCLevel1",
                fontName=self.cfg.base_font,
                fontSize=11,
                leftIndent=0,
                firstLineIndent=-18,
                leading=13,
                spaceBefore=1,
                spaceAfter=1,
            )
        ]

        # Tabellen-Zellenstil (mehrzeilig)
        self.table_para = ParagraphStyle(
            "table_cell",
            fontName=self.cfg.base_font,
            fontSize=self.cfg.small_size,
            leading=self.cfg.small_size + 2,
            # Optionales Verhalten bei langen Wörtern:
            # wordWrap="CJK",  # falls extrem lange Zeichenfolgen umbrechen sollen
        )

    # ---- Doku-Lifecycle
    def start_document(self, path: str) -> _DocWithTOC:
        doc = _DocWithTOC(
            path,
            pagesize=self.cfg.pagesize,
            leftMargin=self.cfg.left_margin_mm * mm,
            rightMargin=self.cfg.right_margin_mm * mm,
            topMargin=self.cfg.top_margin_mm * mm,
            bottomMargin=self.cfg.bottom_margin_mm * mm,
            title=self.cfg.title,
        )
        frame = Frame(
            doc.leftMargin, doc.bottomMargin, doc.width, doc.height,
            id="normal", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0
        )
        template = PageTemplate(
            id="PageWithHeader",
            frames=[frame],
            onPage=lambda canv, d=doc: _on_page(canv, d, self.cfg.title),
        )
        doc.addPageTemplates([template])
        return doc

    def start_toc(self, heading: str = "Inhalt") -> None:
        self.story.append(Paragraph(self.cfg.title, self.style_h1))
        self.story.append(Spacer(1, 6))
        self.story.append(Paragraph(heading, self.style_h2))
        self.story.append(Spacer(1, 4))
        self.story.append(self.toc)
        self.story.append(PageBreak())

    def output(self, path: str) -> None:
        doc = self.start_document(path)
        doc.multiBuild(self.story, canvasmaker=_NumberedCanvas)

    # ---- kleine Helfer
    @staticmethod
    def _fmt_date(v) -> str:
        try:
            dt = pd.to_datetime(v, errors="coerce", dayfirst=True)
            if pd.isna(dt):
                return ""
            return dt.strftime("%d.%m.%Y")
        except Exception:
            return ""

    @staticmethod
    def _s(v) -> str:
        if v is None:
            return ""
        s = str(v)
        return "" if s.lower() == "nan" else s

    @staticmethod
    def _escape(s: str) -> str:
        s = s or ""
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    # ---- ein Konto rendern
    def render_konto_section(self, konto: str, kontobezeichnung: str, df: pd.DataFrame) -> None:
        # Überschrift + Bookmark + TOC
        heading_txt = f"Konto {konto}" + (f" — {kontobezeichnung}" if kontobezeichnung else "")
        p = Paragraph(heading_txt, self.style_h2)
        p._bookmarkName = f"konto-{konto}"
        p._is_konto_heading = True
        p.outlineLevel = 0
        p.keepWithNext = True
        self.story.append(p)
        self.story.append(Spacer(1, 2))

        # Spalten
        headers = ["Datum", "Beleg-Nr.", "Verwendungszweck",
                   "GK", "Gegenkonto Name", "Soll", "Haben", "Saldo kum."]
        rows: List[List] = [headers]

        # Spaltenbreiten (mm → pt)
        col_w_mm = [15, 15, 75, 10, 30, 15, 15, 15]
        col_w_pt = [w * mm for w in col_w_mm]

        # Zeilen aufbauen
        for _, r in df.iterrows():
            datum   = self._fmt_date(r.get("Datum"))
            beleg   = self._s(r.get("Belegnummer"))
            text    = self._s(r.get("Verwendungszweck") or r.get("Text"))
            gegen   = self._s(r.get("Gegenkonto") or r.get("Gegenk."))
            gegen_t = self._s(r.get("Gegenkonto-Text") or r.get("Gegenkontoname"))
            # Geldspalten als String (Formatierung optional vorher erledigen)
            val_soll  = pd.to_numeric(r.get("Soll"), errors="coerce")
            val_haben = pd.to_numeric(r.get("Haben"), errors="coerce")
            saldo = pd.to_numeric(r.get("Saldo kumuliert"), errors="coerce")
            soll  = format_euro(val_soll)
            haben = format_euro(val_haben)
            saldo = format_euro(saldo)

            # Mehrzeilig per Paragraph (nur für lange Textfelder sinnvoll)
            beleg_p = Paragraph(self._escape(beleg), self.table_para)
            text_p    = Paragraph(self._escape(text), self.table_para)
            gegen_t_p = Paragraph(self._escape(gegen_t), self.table_para)

            rows.append([datum, beleg_p, text_p, gegen, gegen_t_p, soll, haben, saldo])

        # Summen robust berechnen
        if "Soll" in df.columns:
            s_ser = df["Soll"] if pd.api.types.is_numeric_dtype(df["Soll"]) else _parse_de_series(df["Soll"])
            soll_sum = float(pd.to_numeric(s_ser, errors="coerce").sum())
        else:
            soll_sum = 0.0

        if "Haben" in df.columns:
            h_ser = df["Haben"] if pd.api.types.is_numeric_dtype(df["Haben"]) else _parse_de_series(df["Haben"])
            haben_sum = float(pd.to_numeric(h_ser, errors="coerce").sum())
        else:
            haben_sum = 0.0

        diff_sum = soll_sum - haben_sum

        # Kompakte Metrik-Tabelle
        soll_sum_fmt  = format_euro(soll_sum)
        haben_sum_fmt = format_euro(haben_sum)
        diff_sum_fmt  = format_euro(diff_sum)

        # Summenzeile hinzufügen
        rows.append([
            "", "", "Summe", "", "", soll_sum_fmt, haben_sum_fmt,diff_sum_fmt
        ])

        # Datentabelle
        tbl = Table(rows, colWidths=col_w_pt, repeatRows=1)
        tbl.setStyle(TableStyle([
            # Header
            ("FONT", (0, 0), (-1, 0), self.cfg.base_font, self.cfg.body_size),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E4F4E4")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),

            # Body
            ("FONT", (0, 1), (-1, -1), self.cfg.base_font, self.cfg.small_size),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (-3, 1), (-1, -1), "RIGHT"),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.black),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F5F5")]),

            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),

            # Summenzeile: letzte Zeile fett + Hintergrund
            ("FONTNAME", (0, -1), (-1, -1), f"{self.cfg.base_font}-Bold"),
            ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E4F4E4")),
            ("TEXTCOLOR", (0, -1), (-1, -1), colors.black),
            ("ALIGN", (-3, -1), (-1, -1), "RIGHT"),

            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        self.story.append(tbl)
        self.story.append(Spacer(1, 8))

    # ---- mehrere Konten rendern (wie zuvor)
    def render_all(self, groups: Iterable[Tuple[str, str, pd.DataFrame]]):
        """
        groups: iterable of (konto, kontobezeichnung, df)
        """
        self.start_toc("Inhalt")
        for konto, bezeichnung, df in groups:
            self.render_konto_section(konto, bezeichnung, df)
