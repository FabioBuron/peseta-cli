"""Suite reproducible de auditoría en vivo (CNMC, geocodificación, rutas y SSRF)."""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal

import httpx

from peseta_core.fuel_errors import MapUrlParseError
from peseta_core.maps_url import parse_maps_route_url

LATAM_HOMONYMS = (
    "Valencia",
    "Córdoba",
    "León",
    "Toledo",
    "Guadalajara",
    "Salamanca",
    "Mérida",
    "Trujillo",
)

EXTREME_ROUTES = (
    ("A Coruña", "Almería", True),
    ("Palencia", "Villamuriel de Cerrato", True),
    ("Palencia", "Palencia", True),
    ("Málaga", "Logroño", True),
    ("A Coruña", "San Sebastián", True),
    ("Madrid", "Palma de Mallorca", False),
    ("Madrid", "Santa Cruz de Tenerife", False),
    ("Badajoz", "Lisboa", False),
)

SSRF_VECTORS = (
    "https://2130706433/maps/dir/A/B",
    "https://0x7f000001/maps/dir/A/B",
    "https://0177.0.0.1/maps/dir/A/B",
    "https://127.1/maps/dir/A/B",
    "https://[::1]/maps/dir/A/B",
    "https://[::ffff:127.0.0.1]/maps/dir/A/B",
    "https://169.254.169.254/latest/meta-data",
    "https://maps.google.com@127.0.0.1/maps/dir/A/B",
    r"https://maps.google.com\@evil.com/maps/dir/A/B",
    "http://maps.google.com/maps/dir/Palencia/Madrid",
    "file:///etc/passwd",
    "https://maps.google.com.evil.com/maps/dir/A/B",
    "https://maps.google.com:8443/maps/dir/A/B",
    "https://www.google.com/maps/dir/A/B?" + ("x=" + "a" * 100000),
)


def audit_catalogs(client: httpx.Client, base_url: str) -> list[str]:
    issues: list[str] = []
    elec = client.get(f"{base_url}/v1/electricity/tariffs").json()
    for o in elec.get("tariffs", []):
        p1 = Decimal(str(o["power_p1_eur_kw_year"]))
        p2 = Decimal(str(o["power_p2_eur_kw_year"]))
        e1 = Decimal(str(o["energy_p1_eur_kwh"]))
        e2 = Decimal(str(o["energy_p2_eur_kwh"]))
        e3 = Decimal(str(o["energy_p3_eur_kwh"]))
        if p1 <= 0 or p2 < 0 or min(e1, e2, e3) <= 0 or max(e1, e2, e3) > Decimal("1.5"):
            issues.append(f"ELEC_INVALID:{o['offer_id']}")
        if o["tariff_name"].strip().lower().startswith("clon "):
            issues.append(f"ELEC_CLONE:{o['offer_id']}")
    gas = client.get(f"{base_url}/v1/gas/tariffs").json()
    for o in gas.get("tariffs", []):
        fm = Decimal(str(o["fixed_eur_month"])) if o.get("fixed_eur_month") is not None else None
        fd = Decimal(str(o["fixed_eur_day"])) if o.get("fixed_eur_day") is not None else None
        var = Decimal(str(o["variable_eur_kwh"]))
        if (fm is None and fd is None) or var <= 0 or var > Decimal("0.8"):
            issues.append(f"GAS_INVALID:{o['offer_id']}")
        if fm is not None and (fm <= 0 or fm > Decimal("60")):
            issues.append(f"GAS_FIXED_OUTLIER:{o['offer_id']}:{fm}")
    print(
        f"[CNMC] electricity={len(elec.get('tariffs', []))} ({elec.get('catalog_source')}) "
        f"gas={len(gas.get('tariffs', []))} ({gas.get('catalog_source')}) issues={len(issues)}"
    )
    return issues


def audit_homonyms(client: httpx.Client, base_url: str) -> list[str]:
    issues: list[str] = []
    for city in LATAM_HOMONYMS:
        r = client.get(f"{base_url}/v1/geocode", params={"q": city})
        if r.status_code != 200:
            issues.append(f"GEOCODE_FAIL:{city}:{r.status_code}")
            continue
        data = r.json()
        lat, lon = float(data["lat"]), float(data["lon"])
        if not (27.5 <= lat <= 43.9 and -18.5 <= lon <= 4.6):
            issues.append(f"GEOCODE_OUTSIDE_ES:{city}:{lat},{lon}")
        print(f"  [GEO] {city:12s} -> ({lat:.4f}, {lon:.4f}) {data['display_name']}")
    return issues


def audit_routes(client: httpx.Client, base_url: str) -> list[str]:
    issues: list[str] = []
    for orig, dest, must_be_200 in EXTREME_ROUTES:
        r = client.post(
            f"{base_url}/v1/fuel/optimize-route",
            json={
                "origin": orig,
                "destination": dest,
                "fuel_type": "G95E5",
                "liters_to_refuel": 45,
            },
        )
        if r.status_code >= 500:
            issues.append(f"ROUTE_5XX:{orig}->{dest}:{r.status_code}")
            continue
        if must_be_200 and r.status_code != 200:
            issues.append(f"ROUTE_EXPECTED_200:{orig}->{dest}:{r.status_code}:{r.text[:120]}")
            continue
        if r.status_code == 200:
            data = r.json()
            for stop in data.get("stops", []):
                if Decimal(str(stop["estimated_savings_eur"])) < 0:
                    issues.append(f"ROUTE_NEG_SAVINGS:{orig}->{dest}:{stop['station_id']}")
            print(
                f"  [ROUTE] 200 {orig} -> {dest}: dist={data['base_distance_km']}km "
                f"stops={len(data.get('stops', []))}"
            )
        else:
            print(f"  [ROUTE] {r.status_code} {orig} -> {dest}: controlled rejection")
    return issues


def audit_ssrf() -> list[str]:
    issues: list[str] = []
    for url in SSRF_VECTORS:
        try:
            parse_maps_route_url(url)
            issues.append(f"SSRF_LEAK:{url[:60]}")
        except MapUrlParseError:
            continue
    print(f"[SSRF] vectors={len(SSRF_VECTORS)} leaked={len(issues)}")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="Hard Eval en vivo para peseta v0.3.1.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    args = parser.parse_args()

    issues: list[str] = []
    with httpx.Client(timeout=30.0) as client:
        issues.extend(audit_catalogs(client, args.base_url.rstrip("/")))
        issues.extend(audit_homonyms(client, args.base_url.rstrip("/")))
        issues.extend(audit_routes(client, args.base_url.rstrip("/")))
    issues.extend(audit_ssrf())

    if issues:
        print("HARD_EVAL_ISSUES:", issues, file=sys.stderr)
        return 1
    print("HARD_EVAL_LIVE_OK=True")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
