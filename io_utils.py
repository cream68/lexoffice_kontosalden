# buchhaltung_app/io_utils.py
from __future__ import annotations

from typing import Iterable, Optional

import pandas as pd
import streamlit as st


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Trimmt Spaltennamen, entfernt doppelte Spaces/NBSP/BOM tolerant."""
    df = df.copy()
    def clean(name: str) -> str:
        name = (name or "").replace("\ufeff", "").replace("\xa0", " ").strip()
        while "  " in name:
            name = name.replace("  ", " ")
        return name
    df.columns = [clean(c) for c in df.columns]
    return df


def load_many_csvs(files: Optional[Iterable], sep: str = ";", quotechar: str = '"') -> pd.DataFrame:
    """Lädt mehrere CSVs robust, alles als String; vereinheitlicht Spaltennamen."""
    if not files:
        return pd.DataFrame()
    frames = []
    for f in files:
        try:
            df = pd.read_csv(f, sep=sep, quotechar=quotechar, dtype=str)
            frames.append(_normalize_columns(df))
        except Exception as e:
            st.error(f"❌ Fehler beim Laden von Datei: {getattr(f, 'name', '—')} — {e}")
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def normalize_beleg(val) -> str | None:
    """Normalisiert Belegnummern (None/leer → None; entfernt .0-Suffixe)."""
    if pd.isna(val):
        return None
    s = str(val).strip()
    if not s or s.lower() == "nan":
        return None
    return pd.Series([s]).str.replace(r"\.0*$", "", regex=True).iloc[0]
