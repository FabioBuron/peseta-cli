#!/usr/bin/env python3
"""Genera un snapshot diario mínimo, comprimido y sin PII del feed oficial MITECO."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from peseta_cli.clients.miteco import (
    _MITECO_FUEL_FIELDS,
    MITECO_STATIONS_URLS,
    MitecoClient,
    _parse_coord,
    _parse_decimal,
    _parse_miteco_fecha,
)

MAX_SNAPSHOT_GZIP_BYTES = 1_048_576
_MIN_BASE_KEYS: tuple[str, ...] = (
    "IDEESS",
    "Rótulo",
    "Provincia",
    "Municipio",
    "Margen",
    "Latitud",
    "Longitud (WGS84)",
    "Horario",
)
_PRICE_KEYS: tuple[str, ...] = tuple(field_name for field_name, _ in _MITECO_FUEL_FIELDS)


def build_minimal_snapshot_payload(
    raw_payload: dict[str, Any],
    *,
    fetched_at_utc: datetime | None = None,
) -> dict[str, Any]:
    """Filtra el feed MITECO conservando solo campos públicos mínimos (sin Dirección ni PII)."""
    raw_list = raw_payload.get("ListaEESSPrecio")
    if not isinstance(raw_list, list):
        raise ValueError("Payload MITECO inválido: falta 'ListaEESSPrecio'.")

    now_dt = (fetched_at_utc or datetime.now(UTC)).astimezone(UTC)
    clean_rows: list[dict[str, str]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        station_id = str(item.get("IDEESS") or "").strip()
        lat = _parse_coord(item.get("Latitud"), min_val=-90.0, max_val=90.0)
        lon = _parse_coord(item.get("Longitud (WGS84)"), min_val=-180.0, max_val=180.0)
        if not station_id or lat is None or lon is None:
            continue

        row: dict[str, str] = {}
        has_price = False
        for key in _PRICE_KEYS:
            raw_val = item.get(key)
            if _parse_decimal(raw_val) is not None:
                row[key] = str(raw_val).strip()
                has_price = True
        if not has_price:
            continue

        for key in _MIN_BASE_KEYS:
            val = item.get(key)
            if val is None:
                continue
            text = str(val).strip()
            if text:
                row[key] = text
        clean_rows.append(row)

    if not clean_rows:
        raise ValueError("Snapshot MITECO vacío tras validar estaciones y precios.")

    miteco_fecha = str(raw_payload.get("Fecha") or "").strip()
    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "source": "miteco_official_snapshot",
        "fetched_at_utc": now_dt.isoformat(),
        "station_count": len(clean_rows),
        "ListaEESSPrecio": clean_rows,
    }
    if miteco_fecha:
        snapshot["Fecha"] = miteco_fecha
    return snapshot


def write_snapshot_files(
    snapshot: dict[str, Any],
    *,
    output_dir: Path,
    max_gzip_bytes: int = MAX_SNAPSHOT_GZIP_BYTES,
) -> dict[str, Any]:
    """Escribe `miteco_snapshot.json.gz` y `miteco_snapshot_meta.json` validando el tamaño."""
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_bytes = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9, mtime=0)
    if len(gz_bytes) > max_gzip_bytes:
        raise ValueError(
            f"Snapshot comprimido ({len(gz_bytes)} B) supera el máximo permitido "
            f"({max_gzip_bytes} B)."
        )

    sha256_hex = hashlib.sha256(gz_bytes).hexdigest()
    gz_path = output_dir / "miteco_snapshot.json.gz"
    meta_path = output_dir / "miteco_snapshot_meta.json"
    gz_path.write_bytes(gz_bytes)

    fetched_dt = datetime.fromisoformat(str(snapshot["fetched_at_utc"])).astimezone(UTC)
    miteco_fecha_dt = _parse_miteco_fecha(snapshot.get("Fecha"), fetched_dt)
    meta: dict[str, Any] = {
        "schema_version": 1,
        "source": "miteco_official_snapshot",
        "fetched_at_utc": fetched_dt.isoformat(),
        "miteco_fecha": snapshot.get("Fecha") or miteco_fecha_dt.isoformat(),
        "station_count": int(snapshot["station_count"]),
        "gzip_bytes": len(gz_bytes),
        "uncompressed_bytes": len(raw_bytes),
        "sha256": sha256_hex,
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def _fetch_live_miteco_raw(*, timeout_seconds: float = 25.0) -> dict[str, Any]:
    """Descarga el feed oficial MITECO usando IPv4 preferente y 1 reintento transitorio."""
    import time

    import httpx

    from peseta_cli.clients.miteco import (
        _classify_miteco_error,
        _create_miteco_http_client,
        _endpoint_label,
        _is_transient_miteco_error,
        _miteco_headers,
    )

    client = _create_miteco_http_client(timeout_seconds, ipv4_only=True)
    errors: list[str] = []
    try:
        for attempt in range(2):
            errors = []
            for url in MITECO_STATIONS_URLS:
                endpoint = _endpoint_label(url)
                try:
                    resp = client.get(url, headers=_miteco_headers())
                    resp.raise_for_status()
                    payload = resp.json()
                    if not isinstance(payload, dict):
                        raise ValueError("JSON MITECO inesperado: raíz no es objeto.")
                    return payload
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    detail = _classify_miteco_error(exc, endpoint=endpoint)
                    errors.append(detail.summary)
                    if attempt == 0 and _is_transient_miteco_error(detail):
                        continue
            if attempt == 0:
                time.sleep(1.0)
        raise RuntimeError(f"No se pudo descargar MITECO oficial: {'; '.join(errors)}")
    finally:
        client.close()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Genera miteco_snapshot.json.gz (< 1 MB, cero PII) y metadatos."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Directorio donde escribir miteco_snapshot.json.gz y miteco_snapshot_meta.json.",
    )
    parser.add_argument(
        "--input-json",
        type=Path,
        default=None,
        help="Archivo JSON MITECO local opcional (para pruebas deterministas sin red).",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=25.0,
        help="Timeout HTTP en segundos para la descarga live de MITECO.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    now_dt = datetime.now(UTC)
    if args.input_json is not None:
        raw_payload = json.loads(args.input_json.read_text(encoding="utf-8"))
        if not isinstance(raw_payload, dict):
            raise ValueError("El archivo --input-json debe contener un objeto JSON.")
    else:
        raw_payload = _fetch_live_miteco_raw(timeout_seconds=args.timeout_seconds)

    snapshot = build_minimal_snapshot_payload(raw_payload, fetched_at_utc=now_dt)
    # Validación defensiva usando el parser real del cliente CLI.
    _ = MitecoClient()
    from peseta_cli.clients.miteco import parse_miteco_stations

    parsed = parse_miteco_stations(snapshot)
    if len(parsed) != snapshot["station_count"]:
        raise ValueError(
            f"Desajuste tras validar estaciones: {len(parsed)} != {snapshot['station_count']}."
        )

    meta = write_snapshot_files(snapshot, output_dir=args.output_dir)
    sys.stdout.write(json.dumps(meta, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
