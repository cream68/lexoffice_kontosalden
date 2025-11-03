# buchhaltung_app/main.py
from __future__ import annotations

import tempfile
from datetime import datetime
from typing import List, Tuple

from pathlib import Path


import pandas as pd
import streamlit as st

from io_utils import load_many_csvs, normalize_beleg
from processing import (
    parse_german_number,
    format_euro,
    build_konto_lookup,
    build_dataframe,
    add_konto_strings,
    add_filter_datum,
    add_gegenkonto_text,
    prepare_export_groups,
)
from pdf_report import PDFReport
from ui_components import (
    sidebar_inputs,
    render_metrics_and_table,
    export_selection,
    info_caption_fpdf,
)

st.set_page_config(page_title="Konto Auswertung", layout="wide")
st.title("📊 Konto-Gruppierung | Soll-Haben | Liefer-/Bezahlt am | PDF mit TOC & Bookmarks")

# ---- Optional: fpdf2-Info (Version + Bookmark-Fähigkeit)
info_caption_fpdf()

# ---- Uploads
uploaded_main_files = st.file_uploader(
    "📁 Hauptbuch CSVs hochladen (mehrere Jahre)", type=["csv"], accept_multiple_files=True
)
uploaded_meta_in_files = st.file_uploader(
    "📥 Eingangsrechnungen CSVs hochladen", type=["csv"], accept_multiple_files=True
)
uploaded_meta_out_files = st.file_uploader(
    "📤 Ausgangsrechnungen CSVs hochladen", type=["csv"], accept_multiple_files=True
)

if not (uploaded_main_files and uploaded_meta_out_files):
    st.info("Bitte mindestens Hauptbuch und Ausgangsrechnungen laden.")
    st.stop()

# ---- Laden & Grundaufbereitung
df_main = load_many_csvs(uploaded_main_files, sep=";", quotechar='"')
df_in = load_many_csvs(uploaded_meta_in_files, sep=";", quotechar='"') if uploaded_meta_in_files else pd.DataFrame()
df_out = load_many_csvs(uploaded_meta_out_files, sep=";", quotechar='"')

# Tolerant: Datumsfelder parsen
for col in ("Datum",):
    if col in df_main.columns:
        df_main[col] = pd.to_datetime(df_main[col].replace("", pd.NA), errors="coerce", dayfirst=True)

for df_meta in (df_in, df_out):
    if df_meta.empty:
        continue
    if "bezahlt am" in df_meta.columns:
        df_meta["bezahlt am"] = pd.to_datetime(df_meta["bezahlt am"], errors="coerce", dayfirst=True)
    if "RG-Datum" in df_meta.columns:
        df_meta["RG-Datum"] = pd.to_datetime(df_meta["RG-Datum"], errors="coerce", dayfirst=True)
    if "Liefer-Datum" in df_meta.columns:
        df_meta["Liefer-Datum"] = pd.to_datetime(
            df_meta["Liefer-Datum"].replace("", pd.NA), errors="coerce", dayfirst=True
        )

# Meta zusammenstellen
meta_out_cols = [c for c in ["RG-Nr.", "RG-Datum", "Liefer-Datum", "bezahlt am"] if c in df_out.columns]
df_meta_out = df_out[meta_out_cols].rename(columns={"RG-Nr.": "Belegnummer"}) if meta_out_cols else pd.DataFrame()

meta_in_cols = [c for c in ["RG-Nr.", "RG-Datum", "bezahlt am"] if c in df_in.columns]
df_meta_in = df_in[meta_in_cols].rename(columns={"RG-Nr.": "Belegnummer"}) if meta_in_cols else pd.DataFrame()

df_meta = pd.concat([df_meta_out, df_meta_in], ignore_index=True) if not (df_meta_out.empty and df_meta_in.empty) else pd.DataFrame()

# Merge vorbereiten: Beleg_key (normalisiert)
if "Belegnummer" not in df_main.columns:
    st.warning("⚠️ Im Hauptbuch fehlt die Spalte 'Belegnummer'. Es wird ohne Meta-Verknüpfung gearbeitet.")
    df_main["Belegnummer"] = None

df_main["Belegnummer"] = df_main["Belegnummer"].astype(str)
df_main["Beleg_key"] = df_main["Belegnummer"].apply(normalize_beleg)

if not df_meta.empty:
    df_meta["Belegnummer"] = df_meta["Belegnummer"].astype(str)
    df_meta["Beleg_key"] = df_meta["Belegnummer"].apply(normalize_beleg)
    df_meta = df_meta.loc[df_meta["Beleg_key"].notna()].drop_duplicates(subset="Beleg_key", keep="first")
else:
    df_meta = pd.DataFrame(columns=["Beleg_key", "RG-Datum", "Liefer-Datum", "bezahlt am"])

# ---- Dataframe bauen (LEFT-Join auf Meta)
df = build_dataframe(df_main, df_meta)

# String-Spalten für Konto/Gegenkonto + Filterdatum + Gegenkonto-Text
df = add_konto_strings(df)
df = add_filter_datum(df)
konto_lookup = build_konto_lookup(df_main)  # Mapping: Konto_str -> Kontobezeichnung
df = add_gegenkonto_text(df, konto_lookup)  # <-- NEU: "Gegenkonto-Text"

# ---- UI: Anzeige-Filter (ein Konto) & optionaler Datumsfilter
display_konto, use_date_filter, date_range = sidebar_inputs(df)
mask_view = (df["Konto_str"] == display_konto)
if use_date_filter and date_range:
    start, end = date_range
    mask_view &= df["Filter_Datum"].between(pd.to_datetime(start), pd.to_datetime(end))

df_view = df.loc[mask_view].copy().sort_values("Filter_Datum", na_position="last")

# ---- Metriken + Tabelle (Datum, Liefer-Datum, bezahlt am, ... inkl. Gegenkonto-Text)
render_metrics_and_table(df_view)

# ---- Export-Auswahl (nur Kontenliste; Datum wird – falls aktiv – mitgenommen)
sel_konten = export_selection(df)
if not sel_konten:
    st.stop()

mask_export = df["Konto_str"].isin(sel_konten)
if use_date_filter and date_range:
    start, end = date_range
    mask_export &= df["Filter_Datum"].between(pd.to_datetime(start), pd.to_datetime(end))

df_export = df.loc[mask_export].copy()

# ---- Gruppieren & PDF bauen (Datum/ Liefer-/ Bezahlt, Gegenkonto + Gegenkonto-Text)
groups_for_pdf = prepare_export_groups(df_export)

# ---- Diagnostics BEFORE the button
st.caption(
    f"📦 PDF-Gruppen: {len(groups_for_pdf)} | "
    f"Zeilen gesamt: {sum(len(g[2]) for g in groups_for_pdf) if groups_for_pdf else 0}"
)

# ---- Export
if st.button("📄 Exportiere als PDF"):
    try:
        out_path = Path(__file__).resolve().parent / "Kontoauszug.pdf"

        pdf = PDFReport(orientation="P", unit="mm", format="A4")
        pdf.alias_nb_pages()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.set_title("Konto Auswertung")
        pdf.add_page()
        pdf.add_top_bookmark("Konto Auswertung")

        if not groups_for_pdf:
            # Always write something so the file exists
            pdf.set_font("Arial", "", 12)
            pdf.multi_cell(0, 8, "Keine Daten für den Export (Filter zu restriktiv oder Gruppierung leer).")
        else:
            for konto, kontobezeichnung, pdf_df in groups_for_pdf:
                pdf.render_table(konto, kontobezeichnung, pdf_df)

        pdf.output(str(out_path))
        st.success(f"✅ PDF gespeichert: {out_path}")

        # Optional download
        with open(out_path, "rb") as f:
            st.download_button(
                label="📥 PDF herunterladen",
                data=f.read(),
                file_name="Kontoauszug.pdf",
                mime="application/pdf",
            )

    except Exception as e:
        st.error("❌ PDF-Erzeugung fehlgeschlagen. Details siehe unten:")
        st.exception(e)