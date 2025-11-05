# buchhaltung_app/main.py
from __future__ import annotations

from pathlib import Path
from io import StringIO
import hashlib
import tempfile
import os
from datetime import datetime
import re
from typing import Dict, List, Tuple

import pandas as pd
import streamlit as st

from pdf_report import PDFReport, PDFReportConfig
from processing import format_euro

# =========================
# Konstanten & Regex
# =========================
_NEG_PARENS = re.compile(r"^\s*\((.+)\)\s*$")

REQUIRED_KEYS = ["Konto", "Datum", "Text", "Soll", "Haben"]
COLMAP_CANDIDATES: Dict[str, List[str]] = {
    "Datum":        ["Datum", "Buchungsdatum", "Belegdatum"],
    "Belegnummer":  ["Belegnummer", "Beleg", "Beleg-Nr.", "Beleg Nr."],
    "Text":         ["Text", "Buchungstext", "Verwendungszweck", "Beschreibung"],
    "Gegenkonto":   ["Gegenkonto", "GegenkontoNr", "Gegenkonto-Nr", "Gegenkonto Nr"],
    "Soll":         ["Soll", "Betrag Soll", "Betrag_Soll"],
    "Haben":        ["Haben", "Betrag Haben", "Betrag_Haben"],
    "Steuer":       ["Steuer", "USt", "MwSt", "Steuersatz", "Steuerbetrag"],
    "Steuerkonto":  ["Steuerkonto", "Konto Steuer", "USt-Konto"],
    "Konto":        ["Konto", "Kontonummer", "Konto_Nr", "Konto-Nr", "Konto Nr"],
    "Kontoname":    ["Kontobezeichnung", "Kontoname", "Bezeichnung"],
}

TARGET_COLUMNS = [
    "Datum",
    "Belegnummer",
    "Text",
    "Gegenkonto",
    "Gegenkontoname",
    "Soll",
    "Haben",
    "Soll-Haben",
    "Saldo kumuliert",
    "Steuer",
    "Steuerkonto",
]

# =========================
# App-Setup
# =========================
st.set_page_config(page_title="Konto-Auswertung (nur Konten)", layout="wide")
st.title("📊 Konto-Auswertung")

# =========================
# Utils & Caching
# =========================
def parse_de_series(series: pd.Series) -> pd.Series:
    """Convert a German-style numeric Series (e.g. '1.234,56' or '(123,45)') to float."""
    s = series.astype(str)
    s = s.str.replace(_NEG_PARENS, r"-\1", regex=True)
    s = (
        s.str.replace("\u00A0", "", regex=False)  # NBSP
         .str.replace(" ", "", regex=False)
         .str.replace(".", "", regex=False)       # thousand sep
         .str.replace(",", ".", regex=False)      # decimal
    )
    return pd.to_numeric(s, errors="coerce")

def _uploaded_files_to_blobs(files) -> List[bytes]:
    if not files:
        return []
    return [f.getvalue() for f in files]

def _hash_blobs(blobs: List[bytes]) -> str:
    h = hashlib.md5()
    for b in blobs:
        h.update(b)
    return h.hexdigest()

@st.cache_data(show_spinner=False)
def _load_csv_from_blobs_cached(blobs_hash: str, blobs: List[bytes], sep: str = ";") -> pd.DataFrame:
    """Schnelles (gecachetes) CSV-Parsing per Datei-Inhalt-Hash."""
    frames: List[pd.DataFrame] = []
    for raw in blobs:
        text = raw.decode("utf-8-sig", errors="ignore")
        try:
            frames.append(pd.read_csv(StringIO(text), sep=sep, engine="pyarrow"))
        except Exception:
            frames.append(pd.read_csv(StringIO(text), sep=sep, engine="python"))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

@st.cache_data(show_spinner=False)
def _parse_dates_once(df: pd.DataFrame, cols: List[str]) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    for c in cols:
        if c in out.columns:
            out[c] = pd.to_datetime(out[c].replace("", pd.NA), errors="coerce", dayfirst=True).dt.date
    return out

def _df_signature(df: pd.DataFrame) -> str:
    if df.empty:
        return "empty"
    h = hashlib.md5()
    h.update("|".join(map(str, df.columns)).encode())
    h.update(pd.util.hash_pandas_object(df, index=True).values.tobytes())
    return h.hexdigest()

def _pick_col(df: pd.DataFrame, candidates: List[str]) -> str | None:
    cols = {c.lower(): c for c in df.columns}
    for c in candidates:
        if c in df.columns:
            return c
    for c in candidates:
        if c.lower() in cols:
            return cols[c.lower()]
    return None

@st.cache_data(show_spinner=False)
def build_konto_lookup(df_main: pd.DataFrame, df_sig: str) -> Dict[str, str]:
    """Kontonummer → Kontoname Lookup auf Basis der Originaldaten."""
    if df_main.empty:
        return {}
    df = df_main.copy()
    konto_col = _pick_col(df, COLMAP_CANDIDATES["Konto"])
    name_col  = _pick_col(df, COLMAP_CANDIDATES["Kontoname"])
    if not konto_col:
        st.error("In der CSV wurde keine Kontonummer-Spalte gefunden (z. B. 'Konto').")
        return {}
    df[konto_col] = df[konto_col].astype(str).str.strip()
    if name_col:
        df[name_col] = df[name_col].astype(str).str.strip()
        m = df[[konto_col, name_col]].dropna().drop_duplicates(subset=[konto_col])
        return dict(zip(m[konto_col], m[name_col]))
    else:
        ks = df[konto_col].dropna().astype(str).str.strip().unique().tolist()
        return {k: "" for k in ks}

@st.cache_data(show_spinner=False)
def build_per_konto_frames(df_main: pd.DataFrame, konto_lookup: Dict[str, str], df_sig: str) -> Dict[str, pd.DataFrame]:
    """Erzeuge pro Konto ein sauber typisiertes DataFrame inklusive Saldenberechnung."""
    result: Dict[str, pd.DataFrame] = {}
    if df_main.empty:
        return result

    df = df_main.copy()

    # Spaltenzuordnung
    C = {k: _pick_col(df, v) for k, v in COLMAP_CANDIDATES.items()}
    missing_core = [k for k in REQUIRED_KEYS if not C.get(k)]
    if missing_core:
        st.error(f"Fehlende Pflichtspalten für die Aufbereitung: {missing_core}")
        return {}

    # Datum
    if C["Datum"]:
        df[C["Datum"]] = pd.to_datetime(df[C["Datum"]], errors="coerce", dayfirst=True).dt.date

    # Gegenkonto & Name
    if C["Gegenkonto"]:
        df["__gegen"] = df[C["Gegenkonto"]].astype(str).str.strip()
        df["Gegenkontoname"] = df["__gegen"].map(konto_lookup).fillna("")
    else:
        df["__gegen"] = ""
        df["Gegenkontoname"] = ""

    # Beträge -> float
    df["__Soll"]  = parse_de_series(df[C["Soll"]])
    df["__Haben"] = parse_de_series(df[C["Haben"]])
    df["__Delta"] = df["__Soll"] - df["__Haben"]

    # Pro Konto aufsplitten + kumulativer Saldo je Konto
    konto_series = df[C["Konto"]].astype(str).str.strip()
    unique_konten = pd.Index(sorted(konto_series.dropna().unique(), key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else k)))

    # Für spätere Sortierung & Anzeige
    def _safe_series(col: str, default=""):
        return df[col] if col and col in df.columns else default

    for kn in unique_konten:
        mask = (konto_series == kn)
        sub = df.loc[mask].copy()

        # innerhalb des Kontos sortieren + kumulierter Saldo
        sub.sort_values(by=[C["Datum"]] if C["Datum"] else sub.index, inplace=True, na_position="last")
        sub["__Saldo_kum"] = sub["__Delta"].cumsum()

        out = pd.DataFrame({
            "Datum":           _safe_series(C["Datum"], default=pd.NaT).loc[sub.index],
            "Belegnummer":     _safe_series(C["Belegnummer"], default=pd.NA).loc[sub.index],
            "Text":            _safe_series(C["Text"], default="").loc[sub.index],
            "Gegenkonto":      _safe_series(C["Gegenkonto"], default="").loc[sub.index].astype(str).str.strip() if C["Gegenkonto"] else "",
            "Gegenkontoname":  sub["Gegenkontoname"],
            "Soll":            sub["__Soll"],
            "Haben":           sub["__Haben"],
            "Soll-Haben":      sub["__Delta"],
            "Saldo kumuliert": sub["__Saldo_kum"],
            "Steuer":          parse_de_series(_safe_series(C["Steuer"], default=pd.Series(index=sub.index, dtype=object)).loc[sub.index]) if C["Steuer"] else pd.NA,
            "Steuerkonto":     _safe_series(C["Steuerkonto"], default="").loc[sub.index],
        }, columns=TARGET_COLUMNS)

        out.reset_index(drop=True, inplace=True)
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

# =========================
# UI
# =========================
konten_liste = sorted(per_konto.keys(), key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else k))
if not konten_liste:
    st.stop()

colA, colB = st.columns([2, 1])
with colA:
    sel_konto = st.selectbox("Konto auswählen", konten_liste, index=0, format_func=lambda k: f"{k} — {konto_lookup.get(k, '')}")
with colB:
    st.metric("Anzahl Konten", len(konten_liste))

df_view = per_konto[sel_konto].copy()

# Anzeige-DF (nicht die Zahlenbasis mutieren)
df_display = df_view.copy()

# Hübsch formatieren (nur Anzeige)
for col in ["Soll", "Haben", "Soll-Haben", "Saldo kumuliert", "Steuer"]:
    if col in df_display.columns:
        df_display[col] = df_display[col].apply(lambda v: format_euro(v))

st.subheader(f"Konto {sel_konto} — Vorschau")
st.dataframe(df_display, hide_index=True)

# Summen (aus Rohwerten, nicht aus formatierten Strings)
soll_sum = pd.to_numeric(df_view["Soll"], errors="coerce").fillna(0).sum()
haben_sum = pd.to_numeric(df_view["Haben"], errors="coerce").fillna(0).sum()
saldo = soll_sum - haben_sum

col1, col2, col3 = st.columns(3)
with col1: st.metric(label="Soll", value=format_euro(soll_sum))
with col2: st.metric(label="Haben", value=format_euro(haben_sum))
with col3: st.metric(label="Saldo", value=format_euro(saldo))

# =========================
# PDF-Export: Gruppen & Auswahl
# =========================
groups_for_pdf_all: List[Tuple[str, str, pd.DataFrame]] = [(k, konto_lookup.get(k, ""), per_konto[k]) for k in konten_liste]

# Standard-Filter: Konten < 10_000
default_values = [konto for konto, _, _ in groups_for_pdf_all if konto.isdigit() and int(konto) < 10_000]

with st.expander("Kontenauswahl", expanded=False):
    sel_konten = st.multiselect(
        "📄 Konten auswählen für den PDF-Druck",
        options=[k for k, _, _ in groups_for_pdf_all],
        format_func=lambda k: f"{k} — {konto_lookup.get(k, '')}",
        default=default_values or [sel_konto],
    )

if not sel_konten:
    st.info("Keine Konten ausgewählt – es wird kein PDF erzeugt.")
    st.stop()

def _konto_sort_key(k: str):
    return (0, int(k)) if k.isdigit() else (1, k)

groups_map = {konto: (konto, name, df) for konto, name, df in groups_for_pdf_all}
selected_groups = [groups_map[k] for k in sorted(sel_konten, key=_konto_sort_key)]

excluded = [k for k, _, _ in groups_for_pdf_all if not (k.isdigit() and int(k) < 10_000)]
if excluded:
    st.warning(f"{len(excluded)} Konten ausgelassen (Konto-Nr. ≥ 10 000): " + ", ".join(excluded[:20]))

st.write("💡 Standardmäßig werden alle Konten mit Nummern unter 10 000 für den PDF-Druck berücksichtigt.")

today_str = datetime.today().strftime("%Y-%m-%d")

if st.button("📄 Exportiere ausgewählte Konten als PDF"):
    try:
        report = PDFReport(PDFReportConfig(title="Konto Auswertung"))

        # 1) Report aufbauen – nur die ausgewählten Konten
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
            file_name=f"{today_str}_Kontosalden aus Lexoffice.pdf",
            mime="application/pdf",
        )

    except Exception as e:
        st.error("❌ PDF-Erzeugung fehlgeschlagen.")
        st.exception(e)
