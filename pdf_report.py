# buchhaltung_app/pdf_report.py
from __future__ import annotations

from typing import List

import pandas as pd
from fpdf import FPDF
from fpdf.table import Table  # optional import; 'self.table(...)' reicht eigentlich
from fpdf.fonts import FontFace

from processing import parse_german_number, format_euro


class PDFReport(FPDF):
    """
    PDF-Report mit:
      - optionalen Bookmarks je Konto (falls von fpdf2 unterstützt)
      - internem TOC-Speicher (write_toc_page schreibt dieses aus)
      - Tabelle mit 'Gegenkonto-Text' direkt nach 'Gegenkonto'
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.toc: List[dict] = []

    # ---- Kopfzeile ----
    def header(self):
        from datetime import datetime

        # kleine Kopfzeile mit Datum & Seitennummer
        self.set_font("Arial", "", 9)
        date_str = datetime.today().strftime("%d.%m.%Y")
        page_info = f"Seite {self.page_no()} von {{nb}}"
        self.cell(0, 5, f"{date_str}    {page_info}", ln=True, align="R")
        self.ln(5)

        # Dokumenttitel
        self.set_font("Arial", "B", 12)
        self.cell(0, 10, self.title, ln=True, align="L")
        self.ln(2)

    # ---- Bookmarks / TOC ----
    def add_top_bookmark(self, title: str):
        if hasattr(self, "bookmark"):
            try:
                self.bookmark(title, level=0, y=self.get_y())
            except Exception:
                pass

    def _add_bookmark(self, title: str, level: int = 1):
        if hasattr(self, "bookmark"):
            try:
                self.bookmark(title, level=level, y=self.get_y())
            except Exception:
                pass

    def _add_toc_entry(self, title: str, level: int = 1, link: int | None = None):
        self.toc.append({"title": title, "level": level, "page": self.page_no(), "link": link})

    def _normalize_text(self, v) -> str:
        return "" if v is None else str(v)

    # ---- TOC-Seite schreiben (am Ende anfügen oder – wenn insert_page verfügbar – vorne einfügen) ----
    def write_toc_page(self, heading: str = "Inhalt", position: str = "auto"):
        can_insert = hasattr(self, "insert_page")
        if position not in ("front", "end", "auto"):
            position = "auto"
        if position == "auto":
            position = "front" if can_insert else "end"

        if position == "front" and can_insert:
            self.insert_page(index=1)
            page_offset = 1
        else:
            self.add_page()
            page_offset = 0

        self.set_font("Arial", "B", 16)
        self.cell(0, 10, heading, ln=True)
        self.ln(2)

        self.set_font("Arial", "", 11)
        left = self.l_margin
        right = self.r_margin
        page_w = self.w - left - right
        dot_w = self.get_string_width(".")
        page_num_w = self.get_string_width("000")

        for entry in self.toc:
            title = entry["title"]
            level = entry["level"]
            page_show = entry["page"] + page_offset
            link_id = entry["link"]

            indent = 6 * max(level - 1, 0)
            self.set_x(left + indent)

            title_w = self.get_string_width(title)
            dots_space = page_w - indent - title_w - page_num_w - 4
            dots_count = max(0, int(dots_space // dot_w))
            dots = "." * dots_count

            self.cell(title_w + 2, 6, title, border=0, ln=0, link=link_id)
            self.cell(self.get_string_width(dots) + 2, 6, dots, border=0, ln=0)
            self.cell(page_num_w, 6, str(page_show), border=0, ln=1, align="R", link=link_id)

    # ---- Tabellendarstellung ----
    def render_table(self, konto: str, kontobezeichnung: str, df: pd.DataFrame):
        title = f"Konto: {konto}" + (f" - {kontobezeichnung}" if kontobezeichnung else "")

        # Bookmark & TOC link
        if hasattr(self, "bookmark"):
            try:
                self.bookmark(title, level=1, y=self.get_y())
            except Exception:
                pass
        link_id = self.add_link()
        self.set_link(link_id, y=self.get_y(), page=self.page_no())
        self.toc.append({"title": title, "level": 1, "page": self.page_no(), "link": link_id})

        # Abschnittstitel
        self.set_font("Arial", "B", 9)
        self.cell(0, 8, title, ln=True)

        # Basis-Schrift für Tabelleninhalt
        self.set_font("Arial", "", 8)

        # Styles (ALLE als FontFace!)
        header_style = FontFace(emphasis="B", fill_color=(230, 230, 230), color=(0, 0, 0))
        zebra_odd    = FontFace(fill_color=(245, 245, 245))
        zebra_even   = None
        totals_style = FontFace(emphasis="B", fill_color=(220, 240, 220))

        # Spalten/Headers
        headers = [
            "Datum", "Liefer-D.", "bezahlt am", "Beleg-Nr.", "Text",
            "Gegenk.", "Gegenk.-Text", "Soll", "Haben"
        ]

        # Spaltenbreiten: A4 (210mm) – Standardränder 10/10 → ~190mm
        printable_w = self.w - self.l_margin - self.r_margin
        col_widths = [15, 15, 15, 15, 30, 10, 30, 15, 15]
        # robust skalieren, falls Margins anders sind
        total_w = sum(col_widths)
        if abs(total_w - printable_w) > 0.1 and total_w > 0:
            scale = printable_w / total_w
            col_widths = [w * scale for w in col_widths]

        aligns = ("L", "L", "L", "L", "L", "L", "L", "R", "R")

        with self.table(
            borders_layout="ALL",
            col_widths=col_widths,
            text_align=aligns,
            line_height=5,
        ) as table:

            # --- HEADER ----
            table.row(headers, style=header_style)

            # --- DATA ROWS ---
            for i, (_, row) in enumerate(df.iterrows()):
                def fmt_date(v):
                    d = pd.to_datetime(v, errors="coerce", dayfirst=True)
                    return d.strftime("%d.%m.%Y") if pd.notna(d) else ""

                datum   = fmt_date(row.get("Datum"))
                liefer  = fmt_date(row.get("Liefer-Datum")) or datum
                bezahlt = fmt_date(row.get("bezahlt am"))
                beleg   = str(row.get("Belegnummer") or "")
                text    = str(row.get("Text") or "")
                gegen   = str(row.get("Gegenk.") or row.get("Gegenkonto") or "")
                gegen_t = str(row.get("Gegenkonto-Text") or "")
                soll    = str(row.get("Soll") or "")
                haben   = str(row.get("Haben") or "")

                row_style = zebra_odd if (i % 2 == 1) else zebra_even
                table.row(
                    [datum, liefer, bezahlt, beleg, text, gegen, gegen_t, soll, haben],
                    style=row_style,
                )

            # --- Totals (berechnet aus df) ---
            soll_sum  = float(df.get("Soll",  pd.Series([], dtype=object)).apply(parse_german_number).sum())
            haben_sum = float(df.get("Haben", pd.Series([], dtype=object)).apply(parse_german_number).sum())
            diff_sum  = soll_sum - haben_sum

            total_soll_str  = format_euro(soll_sum,  for_pdf=True)
            total_haben_str = format_euro(haben_sum, for_pdf=True)
            diff_str        = format_euro(diff_sum,  for_pdf=True)

            table.row(["", "", "", "", "Summe",      "", "", total_soll_str, total_haben_str], style=totals_style)
            table.row(["", "", "", "", "Soll-Haben", "", "", diff_str,       ""              ], style=totals_style)
