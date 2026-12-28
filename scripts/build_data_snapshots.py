#!/usr/bin/env python3
"""Genera snapshots diarios mínimos, comprimidos y sin PII para GitHub Releases."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from peseta_cli import __version__
from peseta_cli.clients.bde import BDE_EURIBOR_CSV_URL, parse_bde_euribor_csv
from peseta_cli.clients.miteco import parse_miteco_stations
from peseta_cli.clients.ree import (
    REE_PVPC_ENDPOINT,
    _parse_ree_pvpc_payload,
    chunk_date_range_monthly,
)
from peseta_core.cnmc import (
    CNMC_PUBLIC_OFFERS_URL,
    CNMC_PUBLIC_PARAMS_URL,
    parse_cnmc_electricity_tariffs,
    parse_cnmc_gas_tariffs,
)
from peseta_core.electricity.calendar import MADRID_TZ, hours_in_local_day
from peseta_core.electricity.simulator import ElectricityTariff
from peseta_core.gas.models import GasTariff
from peseta_core.privacy import PiiLeakError, assert_no_pii

ALL_FEEDS: tuple[str, ...] = ("miteco", "pvpc", "cnmc", "bde")
REE_GEO_IDS: tuple[tuple[int, str], ...] = (
    (8741, "peninsular"),
    (8742, "canarias"),
    (8743, "baleares"),
    (8744, "ceuta"),
    (8745, "melilla"),
)
MAX_GZIP_BYTES = 1_048_576
MAX_BDE_JSON_BYTES = 65_536
_ELEC_ADAPTER = TypeAdapter(list[ElectricityTariff])
_GAS_ADAPTER = TypeAdapter(list[GasTariff])


def _user_agent() -> str:
    return f"peseta-cli/{__version__} (+https://github.com/FabioBuron/peseta-cli)"


def _write_gzip_json(
    payload: dict[str, Any],
    *,
    output_path: Path,
    max_gzip_bytes: int = MAX_GZIP_BYTES,
    context: str,
) -> dict[str, Any]:
    raw_text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    assert_no_pii(raw_text, context=context)
    raw_bytes = raw_text.encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9, mtime=0)
    if len(gz_bytes) > max_gzip_bytes:
        raise ValueError(
            f"{output_path.name} ({len(gz_bytes)} B) supera el máximo ({max_gzip_bytes} B)."
        )
    output_path.write_bytes(gz_bytes)
    return {
        "file": output_path.name,
        "gzip_bytes": len(gz_bytes),
        "uncompressed_bytes": len(raw_bytes),
        "sha256": hashlib.sha256(gz_bytes).hexdigest(),
    }


def build_pvpc_snapshot_payload(
    geos_points: dict[str, list[list[Any]]],
    *,
    fetched_at_utc: datetime,
) -> dict[str, Any]:
    """Valida y empaqueta puntos horarios PVPC (EUR/MWh) por geo_id."""
    clean_geos: dict[str, list[list[Any]]] = {}
    for geo_key, rows in geos_points.items():
        if rows:
            clean_geos[str(geo_key)] = rows
    if not clean_geos:
        raise ValueError("Snapshot PVPC vacío tras procesar las series de REE.")
    return {
        "schema_version": 1,
        "source": "ree_pvpc_official_snapshot",
        "fetched_at_utc": fetched_at_utc.astimezone(UTC).isoformat(),
        "geos": clean_geos,
    }


def _fetch_pvpc_geos_live(
    *,
    now_dt: datetime,
    pvpc_days: int,
    timeout_seconds: float,
) -> dict[str, list[list[Any]]]:
    import httpx

    end_day = now_dt.astimezone(MADRID_TZ).date()
    start_day = end_day - timedelta(days=max(1, pvpc_days) - 1)
    chunks = chunk_date_range_monthly(start_day, end_day)
    headers = {"Accept": "application/json", "User-Agent": _user_agent()}
    geos_out: dict[str, list[list[Any]]] = {}

    with httpx.Client(timeout=timeout_seconds) as client:
        for geo_id, geo_limit in REE_GEO_IDS:
            by_ts: dict[str, float] = {}
            for c_start, c_end in chunks:
                start_local = hours_in_local_day(c_start, MADRID_TZ)[0]
                end_local = hours_in_local_day(c_end, MADRID_TZ)[-1]
                resp = client.get(
                    REE_PVPC_ENDPOINT,
                    params={
                        "start_date": start_local.strftime("%Y-%m-%dT%H:%M"),
                        "end_date": end_local.strftime("%Y-%m-%dT%H:%M"),
                        "time_trunc": "hour",
                        "geo_limit": geo_limit,
                        "geo_ids": str(geo_id),
                    },
                    headers=headers,
                )
                resp.raise_for_status()
                raw_json = resp.json()
                if not isinstance(raw_json, dict):
                    raise ValueError("JSON inesperado de REE: raíz no es objeto.")
                for pt in _parse_ree_pvpc_payload(raw_json):
                    ts_key = pt.ts_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                    by_ts[ts_key] = round(float(pt.price_eur_kwh * 1000), 2)
            if by_ts:
                geos_out[str(geo_id)] = [[ts, by_ts[ts]] for ts in sorted(by_ts)]
    return geos_out


def _sanitize_cnmc_offer_ids(rows: list[dict[str, Any]], *, section: str) -> list[dict[str, Any]]:
    """Sustituye offer_id que coincidan por azar con un patrón CIF/DNI/matrícula."""
    cleaned: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        offer_id = str(row.get("offer_id") or "")
        try:
            assert_no_pii(offer_id, context=f"cnmc.{section}.offer_id")
            cleaned.append(row)
        except PiiLeakError:
            cleaned.append({**row, "offer_id": f"cnmc-{section}-id-{idx:04d}"})
    return cleaned


def build_cnmc_snapshot_payload(
    raw_offers: Any,
    raw_params: Any,
    *,
    fetched_at_utc: datetime,
) -> dict[str, Any]:
    """Parsea y valida ofertas eléctricas y de gas CNMC para snapshot compacto."""
    now_utc = fetched_at_utc.astimezone(UTC)
    madrid_day = now_utc.astimezone(MADRID_TZ).date()
    elec_tariffs = parse_cnmc_electricity_tariffs(raw_offers, reference_date=madrid_day)
    gas_tariffs = parse_cnmc_gas_tariffs(raw_offers, raw_params, reference_date=madrid_day)
    if len(elec_tariffs) < 5 or len(gas_tariffs) < 5:
        raise ValueError(
            f"Snapshot CNMC insuficiente (elec={len(elec_tariffs)}, gas={len(gas_tariffs)})."
        )
    elec_rows = _sanitize_cnmc_offer_ids(
        _ELEC_ADAPTER.dump_python(
            elec_tariffs, mode="json", exclude_none=True, exclude_defaults=True
        ),
        section="elec",
    )
    gas_rows = _sanitize_cnmc_offer_ids(
        _GAS_ADAPTER.dump_python(
            gas_tariffs, mode="json", exclude_none=True, exclude_defaults=True
        ),
        section="gas",
    )
    return {
        "schema_version": 1,
        "source": "cnmc_official_snapshot",
        "snapshot_id": f"cnmc-{madrid_day.isoformat()}",
        "fetched_at_utc": now_utc.isoformat(),
        "electricity": elec_rows,
        "gas": gas_rows,
    }


def _fetch_cnmc_raw_live(*, now_dt: datetime, timeout_seconds: float) -> tuple[Any, Any]:
    import httpx

    madrid_day = now_dt.astimezone(MADRID_TZ).date()
    fecha_str = madrid_day.strftime("%d/%m/%Y")
    headers = {"Accept": "application/json", "User-Agent": _user_agent()}
    with httpx.Client(timeout=timeout_seconds) as client:
        offers_resp = client.get(
            CNMC_PUBLIC_OFFERS_URL,
            params={"fecha": fecha_str},
            headers=headers,
        )
        offers_resp.raise_for_status()
        raw_offers = offers_resp.json()
        raw_params: Any = []
        try:
            params_resp = client.get(
                CNMC_PUBLIC_PARAMS_URL,
                params={"fecha": fecha_str},
                headers=headers,
            )
            if params_resp.status_code == 200:
                raw_params = params_resp.json()
        except (httpx.HTTPError, ValueError):
            raw_params = []
    return raw_offers, raw_params


def build_bde_snapshot_payload(
    csv_bytes: bytes,
    *,
    fetched_at_utc: datetime,
    source_url: str = BDE_EURIBOR_CSV_URL,
) -> dict[str, Any]:
    """Parsea `ti_1_7.csv` de BdE y genera el snapshot JSON del Euríbor 12M."""
    now_utc = fetched_at_utc.astimezone(UTC)
    snap = parse_bde_euribor_csv(
        csv_bytes,
        source_url=source_url,
        verified_at=now_utc.date(),
    )
    return {
        "schema_version": 1,
        "source": "bde_official_snapshot",
        "fetched_at_utc": now_utc.isoformat(),
        "euribor_12m": snap.model_dump(mode="json"),
    }


def _fetch_bde_csv_live(*, timeout_seconds: float) -> bytes:
    import httpx

    with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
        resp = client.get(BDE_EURIBOR_CSV_URL, headers={"User-Agent": _user_agent()})
        resp.raise_for_status()
        return resp.content


def _parse_feeds_arg(raw_feeds: str) -> list[str]:
    cleaned = raw_feeds.strip().lower()
    if not cleaned or cleaned == "all":
        return list(ALL_FEEDS)
    selected: list[str] = []
    for token in cleaned.split(","):
        name = token.strip()
        if not name:
            continue
        if name not in ALL_FEEDS:
            raise ValueError(
                f"Feed no válido: {name!r}. Opciones permitidas: all, {', '.join(ALL_FEEDS)}."
            )
        if name not in selected:
            selected.append(name)
    if not selected:
        raise ValueError("Debes indicar al menos un feed en --feeds.")
    return selected


def _build_miteco_feed(
    *,
    output_dir: Path,
    now_dt: datetime,
    timeout_seconds: float,
    input_json: Path | None,
) -> dict[str, Any]:
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from build_miteco_snapshot import (
        _fetch_live_miteco_raw,
        build_minimal_snapshot_payload,
        write_snapshot_files,
    )

    if input_json is not None:
        raw_payload = json.loads(input_json.read_text(encoding="utf-8"))
        if not isinstance(raw_payload, dict):
            raise ValueError("El archivo --input-miteco-json debe contener un objeto JSON.")
    else:
        raw_payload = _fetch_live_miteco_raw(timeout_seconds=timeout_seconds)

    snapshot = build_minimal_snapshot_payload(raw_payload, fetched_at_utc=now_dt)
    assert_no_pii(json.dumps(snapshot, ensure_ascii=False), context="miteco_snapshot")
    parsed = parse_miteco_stations(snapshot)
    if len(parsed) != snapshot["station_count"]:
        raise ValueError(
            f"Desajuste tras validar estaciones: {len(parsed)} != {snapshot['station_count']}."
        )
    return write_snapshot_files(snapshot, output_dir=output_dir)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Genera snapshots diarios MITECO/PVPC/CNMC/BdE sin PII para GitHub Releases."
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--feeds", type=str, default="all")
    parser.add_argument("--allow-partial", action="store_true")
    parser.add_argument("--pvpc-days", type=int, default=90)
    parser.add_argument("--timeout-seconds", type=float, default=25.0)
    parser.add_argument("--input-miteco-json", type=Path, default=None)
    parser.add_argument("--input-pvpc-json", type=Path, default=None)
    parser.add_argument("--input-cnmc-offers-json", type=Path, default=None)
    parser.add_argument("--input-cnmc-params-json", type=Path, default=None)
    parser.add_argument("--input-bde-csv", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    feeds = _parse_feeds_arg(args.feeds)
    now_dt = datetime.now(UTC)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    meta_feeds: dict[str, dict[str, Any]] = {}
    ok_count = 0

    for feed in feeds:
        try:
            if feed == "miteco":
                info = _build_miteco_feed(
                    output_dir=args.output_dir,
                    now_dt=now_dt,
                    timeout_seconds=args.timeout_seconds,
                    input_json=args.input_miteco_json,
                )
            elif feed == "pvpc":
                if args.input_pvpc_json is not None:
                    raw_pvpc = json.loads(args.input_pvpc_json.read_text(encoding="utf-8"))
                    if not isinstance(raw_pvpc, dict):
                        raise ValueError("El archivo --input-pvpc-json debe ser objeto JSON.")
                    if isinstance(raw_pvpc.get("geos"), dict):
                        geos_points = raw_pvpc["geos"]
                    else:
                        pts = _parse_ree_pvpc_payload(raw_pvpc)
                        geos_points = {
                            "8741": [
                                [
                                    pt.ts_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    round(float(pt.price_eur_kwh * 1000), 2),
                                ]
                                for pt in pts
                            ]
                        }
                else:
                    geos_points = _fetch_pvpc_geos_live(
                        now_dt=now_dt,
                        pvpc_days=args.pvpc_days,
                        timeout_seconds=args.timeout_seconds,
                    )
                pvpc_payload = build_pvpc_snapshot_payload(geos_points, fetched_at_utc=now_dt)
                info = _write_gzip_json(
                    pvpc_payload,
                    output_path=args.output_dir / "pvpc_snapshot.json.gz",
                    context="pvpc_snapshot",
                )
                info["geo_count"] = len(pvpc_payload["geos"])
            elif feed == "cnmc":
                if args.input_cnmc_offers_json is not None:
                    raw_offers = json.loads(args.input_cnmc_offers_json.read_text(encoding="utf-8"))
                    raw_params: Any = (
                        json.loads(args.input_cnmc_params_json.read_text(encoding="utf-8"))
                        if args.input_cnmc_params_json is not None
                        else []
                    )
                else:
                    raw_offers, raw_params = _fetch_cnmc_raw_live(
                        now_dt=now_dt,
                        timeout_seconds=args.timeout_seconds,
                    )
                cnmc_payload = build_cnmc_snapshot_payload(
                    raw_offers,
                    raw_params,
                    fetched_at_utc=now_dt,
                )
                info = _write_gzip_json(
                    cnmc_payload,
                    output_path=args.output_dir / "cnmc_snapshot.json.gz",
                    context="cnmc_snapshot",
                )
                info["electricity_count"] = len(cnmc_payload["electricity"])
                info["gas_count"] = len(cnmc_payload["gas"])
            else:
                if args.input_bde_csv is not None:
                    csv_bytes = args.input_bde_csv.read_bytes()
                else:
                    csv_bytes = _fetch_bde_csv_live(timeout_seconds=args.timeout_seconds)
                bde_payload = build_bde_snapshot_payload(csv_bytes, fetched_at_utc=now_dt)
                raw_text = json.dumps(bde_payload, indent=2, ensure_ascii=False) + "\n"
                assert_no_pii(raw_text, context="bde_euribor_snapshot")
                raw_bytes = raw_text.encode("utf-8")
                if len(raw_bytes) > MAX_BDE_JSON_BYTES:
                    raise ValueError(
                        f"bde_euribor_snapshot.json ({len(raw_bytes)} B) supera el máximo "
                        f"({MAX_BDE_JSON_BYTES} B)."
                    )
                out_bde = args.output_dir / "bde_euribor_snapshot.json"
                out_bde.write_bytes(raw_bytes)
                info = {
                    "file": out_bde.name,
                    "bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    "reference_period": bde_payload["euribor_12m"]["reference_period"],
                }
            meta_feeds[feed] = {"status": "ok", **info}
            ok_count += 1
        except Exception as exc:
            meta_feeds[feed] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            if not args.allow_partial:
                raise

    meta = {
        "schema_version": 1,
        "generated_at_utc": now_dt.isoformat(),
        "feeds": meta_feeds,
    }
    meta_path = args.output_dir / "data_snapshots_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(meta, ensure_ascii=False) + "\n")
    return 0 if ok_count >= 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
