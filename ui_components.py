# buchhaltung_app/ui_components.py
from __future__ import annotations

from typing import List, Optional, Tuple

import fpdf as fpdf_pkg
import pandas as pd
import streamlit as st

from processing import parse_german_number, format_euro


def info_caption_fpdf():
    """Zeigt fpdf2-Version & Bookmark-Fähigkeit im UI an (für Debug/Transparenz)."""
    from fpdf import FPDF
    version = getattr(fpdf_pkg, "__version__", "?")
    has_bookmark = "ja" if hasattr(FPDF, "bookmark") else "nein"
    st.caption(f"FPDF-Version: {version} | bookmark(): {has_bookmark}")


def sidebar_inputs(df: pd.DataFrame) -> Tuple[str, bool, Optional[Tuple[str, str]]]:
    """Anzeige-Filter: EIN Konto + optionaler Datumsfilter (für Darstellung)."""
    st.subheader("🖥️ Anzeige-Filter (nur Darstellung)")
    display_options = sorted([k for k in df["Konto_str"].dropna().unique().tolist() if str(k).lower() != "nan"])
    numeric = [k for k in display_options if str(k).replace(".", "", 1).isdigit()]
    numeric_sorted = sorted(numeric, key=lambda x: float(x))
    default_display = next((k for k in numeric_sorted if float(k) < 10000), display_options[0] if display_options else "")

    colA, colB = st.columns([1, 1])
    with colA:
        display_konto = st.selectbox(
            "👁️ Konto zur Darstellung (einzeln)",
            options=display_options,
            index=display_options.index(default_display) if default_display in display_options else 0,
        )
    with colB:
        use_date_filter = st.toggle("📅 Datum-Filter für Darstellung aktivieren", value=False)

    date_range = None
    if use_date_filter:
        mask = df["Konto_str"] == display_konto
        min_dt = pd.to_datetime(df.loc[mask, "Filter_Datum"].min(), errors="coerce")
        max_dt = pd.to_datetime(df.loc[mask, "Filter_Datum"].max(), errors="coerce")
        if pd.isna(min_dt) or pd.isna(max_dt):
            min_dt = max_dt = pd.Timestamp.today().normalize()
        start, end = st.date_input("Zeitraum (für Darstellung)", value=(min_dt.date(), max_dt.date()))
        date_range = (str(start), str(end))

    return display_konto, use_date_filter, date_range


def render_metrics_and_table(df_view: pd.DataFrame) -> None:
    """Zeigt Kennzahlen & Tabelle (inkl. Gegenkonto-Text) an."""
    dfv = df_view.copy()
    dfv["Datum"] = pd.to_datetime(dfv["Datum"].replace("", pd.NA), errors="coerce", dayfirst=True).dt.date
    dfv["Soll_raw"] = dfv["Soll"].apply(parse_german_number) if "Soll" in dfv.columns else 0.0
    dfv["Haben_raw"] = dfv["Haben"].apply(parse_german_number) if "Haben" in dfv.columns else 0.0

    sum_soll = float(dfv["Soll_raw"].sum()) if "Soll_raw" in dfv.columns else 0.0
    sum_haben = float(dfv["Haben_raw"].sum()) if "Haben_raw" in dfv.columns else 0.0
    diff = sum_soll - sum_haben

    st.subheader("📊 Gefilterte Daten (Darstellung)")
    col1, col2, col3 = st.columns(3)
    col1.metric("Summe Soll", format_euro(sum_soll))
    col2.metric("Summe Haben", format_euro(sum_haben))
    col3.metric("Soll − Haben", format_euro(diff))

    # Anzeige-Spalten inkl. Gegenkonto-Text
    show_cols = [
        "Datum",
        "Liefer-Datum",
        "bezahlt am",
        "Belegnummer",
        "Text",
        "Gegenkonto",
        "Gegenkonto-Text",  # sichtbar in der UI
        "Soll",
        "Haben",
    ]
    for c in show_cols:
        if c not in dfv.columns:
            dfv[c] = ""
    st.dataframe(dfv[show_cols].drop(columns=["Soll_raw", "Haben_raw"], errors="ignore"))


def export_selection(df: pd.DataFrame) -> List[str]:
    """Multiselect der zu exportierenden Konten; default: alle < 10000 (aufsteigend)."""
    st.subheader("🗂️ Export-Auswahl (nur für PDF)")
    options = sorted([k for k in df["Konto_str"].dropna().unique().tolist() if str(k).lower() != "nan"])
    numeric = []
    for k in options:
        try:
            if float(k) < 10000:
                numeric.append(k)
        except ValueError:
            pass
    default = sorted(numeric, key=lambda x: float(x)) if numeric else options
    sel = st.multiselect("🔢 Konto-Nummern auswählen (Export)", options=options, default=default)
    st.caption(f"Für den Export ausgewählt: {', '.join(sel) if sel else '—'}")
    return sel
