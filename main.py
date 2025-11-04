# buchhaltung_app/main.py
from __future__ import annotations

from pathlib import Path
from io import StringIO
import hashlib
import tempfile
import os
from datetime import datetime

import pandas as pd
import streamlit as st
import re

from pdf_report import PDFReport, PDFReportConfig

from processing import format_euro

_NEG_PARENS = re.compile(r"^\s*\((.+)\)\s*$")

# =========================
# App-Setup
# =========================
st.set_page_config(page_title="Konto-Auswertung (nur Konten)", layout="wide")
st.title("📊 Konto-Auswertung")

# =========================
# Utils & Caching
# =========================
def parse_de_series(series: pd.Series) -> pd.Series:
    """Convert a German-style numeric Series (e.g. '1.234,56') to float.
    Handles parentheses for negatives and missing values gracefully."""
    s = series.astype(str)
    s = s.str.replace(_NEG_PARENS, r"-\1", regex=True)
    s = (
        s.str.replace("\u00A0", "", regex=False)  # NBSP
         .str.replace(" ", "", regex=False)
         .str.replace(".", "", regex=False)       # thousand sep
         .str.replace(",", ".", regex=False)      # decimal
    )
    return pd.to_numeric(s, errors="coerce")

def _uploaded_files_to_blobs(files) -> list[bytes]:
    if not files:
        return []
    return [f.getvalue() for f in files]

def _hash_blobs(blobs: list[bytes]) -> str:
    h = hashlib.md5()
    for b in blobs:
        h.update(b)
    return h.hexdigest()

@st.cache_data(show_spinner=False)
def _load_csv_from_blobs_cached(blobs_hash: str, blobs: list[bytes], sep=";"):
    """Schnelles (gecachetes) CSV-Parsing per Datei-Inhalt-Hash."""
    frames = []
    for raw in blobs:
        text = raw.decode("utf-8-sig", errors="ignore")
        try:
            frames.append(pd.read_csv(StringIO(text), sep=sep, engine="pyarrow"))
        except Exception:
            frames.append(pd.read_csv(StringIO(text), sep=sep, engine="python"))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

@st.cache_data(show_spinner=False)
def _parse_dates_once(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    if df.empty:
        return df
    df = df.copy()
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c].replace("", pd.NA), errors="coerce", dayfirst=True).dt.date
    return df

def _df_signature(df: pd.DataFrame) -> str:
    if df.empty:
        return "empty"
    h = hashlib.md5()
    h.update("|".join(map(str, df.columns)).encode())
    h.update(pd.util.hash_pandas_object(df, index=True).values.tobytes())
    return h.hexdigest()

@st.cache_data(show_spinner=False)
def build_konto_lookup(df_main: pd.DataFrame, df_sig: str) -> dict[str, str]:
    if df_main.empty:
        return {}
    df = df_main.copy()
    konto_cols = [c for c in df.columns if c.lower() in ("konto", "kontonummer", "konto_nr", "konto-nr", "konto nr")]
    name_cols  = [c for c in df.columns if c.lower() in ("kontobezeichnung", "kontoname", "bezeichnung")]
    if not konto_cols:
        st.error("In der CSV wurde keine Kontonummer-Spalte gefunden (z. B. 'Konto').")
        return {}
    name_col = name_cols[0] if name_cols else None
    konto_col = konto_cols[0]
    df[konto_col] = df[konto_col].astype(str).str.strip()
    if name_col:
        df[name_col] = df[name_col].astype(str).str.strip()
        m = df[[konto_col, name_col]].dropna().drop_duplicates(subset=[konto_col])
        return dict(zip(m[konto_col], m[name_col]))
    else:
        ks = df[konto_col].dropna().unique().tolist()
        return {k: "" for k in ks}

@st.cache_data(show_spinner=False)
def build_per_konto_frames(df_main: pd.DataFrame, konto_lookup: dict[str, str], df_sig: str):
    result: dict[str, pd.DataFrame] = {}
    if df_main.empty:
        return result

    df = df_main.copy()

    colmap_candidates = {
        "Datum": ["Datum", "Buchungsdatum", "Belegdatum"],
        "Belegnummer": ["Belegnummer", "Beleg", "Beleg-Nr.", "Beleg Nr."],
        "Text": ["Text", "Buchungstext", "Verwendungszweck", "Beschreibung"],
        "Gegenkonto": ["Gegenkonto", "GegenkontoNr", "Gegenkonto-Nr", "Gegenkonto Nr"],
        "Soll": ["Soll", "Betrag Soll", "Betrag_Soll"],
        "Haben": ["Haben", "Betrag Haben", "Betrag_Haben"],
        "Steuer": ["Steuer", "USt", "MwSt", "Steuersatz", "Steuerbetrag"],
        "Steuerkonto": ["Steuerkonto", "Konto Steuer", "USt-Konto"],
        "Konto": ["Konto", "Kontonummer", "Konto_Nr", "Konto-Nr", "Konto Nr"],
    }

    def pick(colnames):
        for c in colnames:
            if c in df.columns:
                return c
        lower = {c.lower(): c for c in df.columns}
        for c in colnames:
            if c.lower() in lower:
                return lower[c.lower()]
        return None

    C = {k: pick(v) for k, v in colmap_candidates.items()}
    missing_core = [k for k in ["Konto", "Datum", "Text", "Soll", "Haben"] if not C[k]]
    if missing_core:
        st.error(f"Fehlende Pflichtspalten für die Aufbereitung: {missing_core}")
        return {}

    if C["Datum"]:
        df[C["Datum"]] = pd.to_datetime(df[C["Datum"]], errors="coerce", dayfirst=True).dt.date

    if C["Gegenkonto"]:
        df["__gegen"] = df[C["Gegenkonto"]].astype(str).str.strip()
        df["Gegenkontoname"] = df["__gegen"].map(konto_lookup).fillna("")
    else:
        df["__gegen"] = ""
        df["Gegenkontoname"] = ""

    TARGET = ["Datum","Belegnummer","Text","Gegenkonto","Gegenkontoname","Soll","Haben","Steuer","Steuerkonto"]

    konto_series = df[C["Konto"]].astype(str).str.strip()
    unique_konten = pd.Index(sorted(konto_series.dropna().unique()))
    for kn in unique_konten:
        sub = df[konto_series == kn]
        out = pd.DataFrame({
            "Datum":        sub[C["Datum"]] if C["Datum"] else pd.NaT,
            "Belegnummer":  sub[C["Belegnummer"]] if C["Belegnummer"] else pd.NA,
            "Text":         sub[C["Text"]] if C["Text"] else "",
            "Gegenkonto":   sub[C["Gegenkonto"]].astype(str).str.strip() if C["Gegenkonto"] else "",
            "Gegenkontoname": sub["Gegenkontoname"],
            "Soll":         parse_de_series(sub[C["Soll"]]),
            "Haben":        parse_de_series(sub[C["Haben"]]),
            "Steuer":       parse_de_series(sub[C["Steuer"]]),
            "Steuerkonto":  sub[C["Steuerkonto"]] if C["Steuerkonto"] else "",
        }, columns=TARGET)
        out = out.sort_values(["Datum"], na_position="last").reset_index(drop=True)
        result[str(kn)] = out

    return result

# =========================
# Datei-Upload (kein Default mehr)
# =========================
with st.sidebar:
    uploaded = st.file_uploader("📁 Hauptbuch CSV(s) hochladen", type=["csv"], accept_multiple_files=True)

if not uploaded:
    st.error("Bitte lade mindestens eine Hauptbuch-CSV hoch. (Kein Default mehr vorhanden.)")
    st.stop()

blobs = _uploaded_files_to_blobs(uploaded)
df_main = _load_csv_from_blobs_cached(_hash_blobs(blobs), blobs, sep=";")
df_main = _parse_dates_once(df_main, ["Datum", "Buchungsdatum", "Belegdatum"])

# =========================
# 1) Map Kontonummer -> Kontoname
# =========================
sig = _df_signature(df_main)
konto_lookup = build_konto_lookup(df_main, sig)

# =========================
# 2) Pro-Konto-DataFrames (gecached)
# =========================
per_konto = build_per_konto_frames(df_main, konto_lookup, sig)
st.success(f"🔒 Gecachte Konto-DataFrames erstellt: {len(per_konto)} Stück.")

# UI
konten_liste = sorted(per_konto.keys())
if not konten_liste:
    st.stop()

colA, colB = st.columns([2,1])
with colA:
    sel_konto = st.selectbox("Konto auswählen", konten_liste, index=0)
with colB:
    st.metric("Anzahl Konten", len(konten_liste))

df_view = per_konto[sel_konto]
df_view_calc = df_view
st.subheader(f"Konto {sel_konto} — Vorschau")
soll = pd.to_numeric(df_view["Soll"], errors="coerce").fillna(0.0)
haben = pd.to_numeric(df_view["Haben"], errors="coerce").fillna(0.0)

df_view["Soll-Haben"] = (soll - haben)
df_view["Saldo kumuliert"] = df_view["Soll-Haben"].cumsum()

# (optional) Pretty rounding for display
df_view["Soll"] = df_view["Soll"]
df_view["Haben"] = df_view["Haben"].round(2)
df_view["Soll-Haben"] = df_view["Soll-Haben"].round(2)
df_view["Saldo kumuliert"] = df_view["Saldo kumuliert"].round(2)

cols = list(df_view.columns)
for col in ["Soll-Haben", "Saldo kumuliert"]:
    if col in cols:
        cols.remove(col)
insert_at = cols.index("Haben") + 1 if "Haben" in cols else len(cols)
cols = cols[:insert_at] + ["Soll-Haben", "Saldo kumuliert"] + cols[insert_at:]
df_view = df_view[cols]
# choose columns to hide
hidden_cols = ["Soll-Haben", "Steuer", "Steuerkonto"]

df_view = df_view.drop(columns=hidden_cols, errors="ignore")
for col in ["Soll", "Haben", "Soll-Haben", "Saldo kumuliert"]:
    if col in df_view.columns:
        df_view[col] = df_view[col].apply(lambda v: format_euro(v))
        
st.dataframe(df_view, hide_index=True)

col1, col2, col3 = st.columns(3)
soll_sum = df_view_calc["Soll"].sum()
haben_sum = df_view_calc["Haben"].sum()
saldo = soll_sum - haben_sum
with col1: st.metric(label="Soll", value=f"{soll_sum:,.2f} €")
with col2: st.metric(label="Haben", value=f"{haben_sum:,.2f} €")
with col3: st.metric(label="Saldo", value=f"{saldo:,.2f} €")

# ---- PDF Export: temporär erzeugen & direkt zum Download anbieten
# ---- Gruppen bauen & ggf. einschränken
groups_for_pdf_all = [(k, konto_lookup.get(k, ""), per_konto[k]) for k in konten_liste]
groups_for_pdf = [
    (konto, name, df)
    for konto, name, df in groups_for_pdf_all
    if konto.isdigit() and int(konto) < 10_000
]
groups_for_pdf.sort(key=lambda x: int(x[0]))
excluded = [k for k, _, _ in groups_for_pdf_all if not (k.isdigit() and int(k) < 10_000)]
if excluded:
    st.warning(f"{len(excluded)} Konten ausgelassen (Konto-Nr. ≥ 10 000): " + ", ".join(excluded[:20]))

st.write("💡 Standardmäßig werden alle Konten mit Nummern unter 10 000 für den PDF-Druck berücksichtigt.")

# Auswahloptionen: "1000 – Kasse"
konto_labels = [f"{konto} — {konto_lookup.get(konto, '')}" for konto, _, _ in groups_for_pdf_all]
konto_values = [konto for konto, _, _ in groups_for_pdf_all]

# Standardauswahl = alle Konten < 10 000
default_values = [konto for konto, _, _ in groups_for_pdf_all if konto.isdigit() and int(konto) < 10_000]
with st.expander("Kontenauswahl",expanded=False):
    sel_konten = st.multiselect(
        "📄 Konten auswählen für den PDF-Druck",
        options=konto_values,
        format_func=lambda k: f"{k} — {konto_lookup.get(k, '')}",
        default=default_values,
    )

if not sel_konten:
    st.info("Keine Konten ausgewählt – es wird kein PDF erzeugt.")
    st.stop()
# Map: Konto -> (konto, name, df)
groups_map = {konto: (konto, name, df) for konto, name, df in groups_for_pdf_all}

# Baue die finalen Gruppen in gewählter Reihenfolge (numerisch sortiert, non-digit ans Ende)
def _konto_sort_key(k: str):
    return (0, int(k)) if k.isdigit() else (1, k)

selected_groups = [groups_map[k] for k in sorted(sel_konten, key=_konto_sort_key)]

today_str = datetime.today().strftime("%Y-%m-%d")

if st.button("📄 Exportiere alle Konten als PDF"):
    try:
        report = PDFReport(PDFReportConfig(title="Konto Auswertung"))

        # 1) Report aufbauen – NUR die ausgewählten Konten
        report.render_all(selected_groups)

        # 2) In temporärer Datei schreiben
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            report.output(tmp_path)
            with open(tmp_path, "rb") as f:
                pdf_bytes = f.read()
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

        # 3) Direkt als Download anbieten
        st.download_button(
            label="📥 PDF herunterladen",
            data=pdf_bytes,
            file_name=f"Kontoauszug_{today_str}.pdf",
            mime="application/pdf",
        )

    except Exception as e:
        st.error("❌ PDF-Erzeugung fehlgeschlagen.")
        st.exception(e)