# buchhaltung_app/processing.py
from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

import pandas as pd


# ---------- Zahlenformatierung ----------

def parse_german_number(val) -> float:
    """Wandelt '1.234,56' ⇒ 1234.56. Ungültig ⇒ 0.0"""
    try:
        return float(str(val).replace(".", "").replace(",", ".").replace(" ", ""))
    except Exception:
        return 0.0


def format_euro(val: float, for_pdf: bool = False) -> str:
    formatted = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return formatted if for_pdf else f"{formatted} €"


# ---------- DataFrame-Aufbereitung ----------

def build_dataframe(df_main: pd.DataFrame, df_meta: pd.DataFrame) -> pd.DataFrame:
    """LEFT-Join Hauptbuch→Meta über Beleg_key; behält alle Hauptbuchzeilen."""
    df = pd.merge(
        df_main,
        df_meta[["Beleg_key", "RG-Datum", "Liefer-Datum", "bezahlt am"]] if not df_meta.empty else df_meta,
        on="Beleg_key",
        how="left",
        suffixes=("", "_meta"),
    )
    # Norm-Datumsfelder
    for col in ("Liefer-Datum", "RG-Datum"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce", dayfirst=True)
    # Gegenkonto-Alias
    if "Gegenkonto" not in df.columns and "Gegenk." in df.columns:
        df = df.rename(columns={"Gegenk.": "Gegenkonto"})
    return df


def add_konto_strings(df: pd.DataFrame) -> pd.DataFrame:
    """Erzeugt string-normalisierte Spalten Konto_str / Gegenkonto_str."""
    df = df.copy()
    def norm(s):
        return (
            pd.Series([s]).astype(str).str.replace(r"\.0*$", "", regex=True).str.strip().iloc[0]
            if pd.notna(s) else ""
        )
    if "Konto" in df.columns:
        df["Konto_str"] = df["Konto"].apply(norm)
    else:
        df["Konto_str"] = ""
    if "Gegenkonto" in df.columns:
        df["Gegenkonto_str"] = df["Gegenkonto"].apply(norm)
    else:
        df["Gegenkonto_str"] = ""
    return df


def add_filter_datum(df: pd.DataFrame) -> pd.DataFrame:
    """Setzt Filter_Datum: Liefer-Datum > RG-Datum > Datum (Hauptbuch)."""
    df = df.copy()
    if "Liefer-Datum" in df.columns:
        df["Liefer-Datum"] = pd.to_datetime(df["Liefer-Datum"], errors="coerce", dayfirst=True)
    if "RG-Datum" in df.columns:
        df["RG-Datum"] = pd.to_datetime(df["RG-Datum"], errors="coerce", dayfirst=True)
    if "Datum" in df.columns:
        df["Datum"] = pd.to_datetime(df["Datum"], errors="coerce", dayfirst=True)

    df["Filter_Datum"] = df.get("Liefer-Datum")
    df["Filter_Datum"] = df["Filter_Datum"].fillna(df.get("RG-Datum"))
    if "Datum" in df.columns:
        df["Filter_Datum"] = df["Filter_Datum"].fillna(df["Datum"])
    return df


def build_konto_lookup(df_main: pd.DataFrame) -> Dict[str, str]:
    """
    Erzeugt Lookup von Konto_str → Kontobezeichnung.
    Nutzt df_main (Hauptbuch), falls 'Kontobezeichnung' vorhanden ist.
    """
    if "Konto" not in df_main.columns:
        return {}
    tmp = df_main[["Konto", "Kontobezeichnung"]].dropna(subset=["Konto"]).copy()
    tmp["Konto_str"] = (
        tmp["Konto"].astype(str).str.replace(r"\.0*$", "", regex=True).str.strip()
    )
    tmp = tmp.drop_duplicates(subset="Konto_str", keep="first")
    return dict(zip(tmp["Konto_str"], tmp.get("Kontobezeichnung", "")))


def add_gegenkonto_text(df: pd.DataFrame, lookup: Dict[str, str]) -> pd.DataFrame:
    """Fügt Spalte 'Gegenkonto-Text' anhand Gegenkonto_str → Kontobezeichnung hinzu."""
    df = df.copy()
    df["Gegenkonto-Text"] = df.get("Gegenkonto_str", "").map(lookup).fillna("")
    return df


# ---------- Exportvorbereitung ----------

def _calc_totals(group: pd.DataFrame) -> Tuple[float, float, float]:
    group = group.copy()
    group["Soll_raw"] = group["Soll"].apply(parse_german_number) if "Soll" in group.columns else 0.0
    group["Haben_raw"] = group["Haben"].apply(parse_german_number) if "Haben" in group.columns else 0.0
    sum_soll = float(group["Soll_raw"].sum())
    sum_haben = float(group["Haben_raw"].sum())
    diff = sum_soll - sum_haben
    return sum_soll, sum_haben, diff


def prepare_export_groups(df_export: pd.DataFrame) -> List[Tuple[str, str, pd.DataFrame]]:
    """
    Gruppiert nach Konto_str; baut DataFrame je Konto für PDF.
    Enthält Spalten: Datum, Liefer-Datum, bezahlt am, Belegnummer, Text, Gegenkonto, Gegenkonto-Text, Soll, Haben
    """
    if df_export.empty:
        return []

    df = df_export.copy()

    # numerisch sortierte Konten (numeric first, then lexicographic)
    df["Konto_num"] = pd.to_numeric(df["Konto_str"], errors="coerce")
    df = df.sort_values(by=["Konto_num", "Konto_str", "Filter_Datum"], ascending=[True, True, True])

    rendered: List[Tuple[str, str, pd.DataFrame]] = []

    for konto, group in df.groupby("Konto_str", sort=False, dropna=False):
        group = group.copy()

        # Kontobezeichnung (falls vorhanden)
        kontobez = ""
        for c in ("Kontobezeichnung", "Konto-Bezeichnung", "Bezeichnung", "Konto Bez."):
            if c in group.columns:
                kontobez = str(group[c].iloc[0] or "")
                break

        # Datum-Fallback (falls einzelne Zeilen kein 'Datum' haben)
        if "Datum" not in group.columns:
            group["Datum"] = pd.NaT
        mask_missing = group["Datum"].isna()
        if mask_missing.any():
            if "RG-Datum" in group.columns:
                group.loc[mask_missing, "Datum"] = group.loc[mask_missing, "RG-Datum"]
                mask_missing = group["Datum"].isna()
            if mask_missing.any() and "Filter_Datum" in group.columns:
                group.loc[mask_missing, "Datum"] = group.loc[mask_missing, "Filter_Datum"]

        # Summen
        sum_soll, sum_haben, diff = _calc_totals(group)

        # Beträge formatieren
        group["Soll"] = group["Soll"].apply(parse_german_number).apply(lambda x: format_euro(x, for_pdf=True))
        group["Haben"] = group["Haben"].apply(parse_german_number).apply(lambda x: format_euro(x, for_pdf=True))

        # Anzeige-Spalten inkl. NEU: Gegenkonto-Text
        display_cols = [
            "Datum",
            "Liefer-Datum",
            "bezahlt am",
            "Belegnummer",
            "Text",
            "Gegenkonto",
            "Gegenkonto-Text",   # <-- neue Spalte direkt nach Gegenkonto
            "Soll",
            "Haben",
        ]
        for c in display_cols:
            if c not in group.columns:
                group[c] = ""

        pdf_df = pd.concat([group[display_cols]], ignore_index=True).fillna("")
        rendered.append((konto, kontobez, pdf_df))

    return rendered
