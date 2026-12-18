"""Tests unitarios y Hypothesis del parser Google/Apple Maps y protección anti-SSRF."""

from __future__ import annotations

import asyncio
import os

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from peseta_cli.clients.maps_resolver import resolve_short_maps_url
from peseta_core.fuel import GeoPoint, MapUrlParseError
from peseta_core.maps_url import (
    APPLE_MAPS_MULTISTOP_WARNING,
    is_allowed_maps_host,
    is_allowed_short_maps_host,
    looks_like_maps_url,
    parse_maps_route_url,
    validate_maps_url_security,
)
from peseta_server.db.memory import InMemoryServerRepository
from peseta_server.routing.geocoder import GeocoderService
from peseta_server.routing.optimizer import FuelRouteOrchestrator
from peseta_server.routing.valhalla import ValhallaMatrixEntry, ValhallaRouteSummary

pytestmark = pytest.mark.unit

settings.register_profile("ci", max_examples=100, deadline=None, derandomize=True)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))

_ALLOWED_HOSTS = {
    "google.com",
    "www.google.com",
    "google.es",
    "www.google.es",
    "maps.google.com",
    "maps.google.es",
    "maps.apple.com",
}


def test_parse_google_and_apple_maps_route_formats() -> None:
    """Soporta Google Maps largo/API/coordenadas y Apple Maps con paradas."""
    long_g = parse_maps_route_url(
        "https://www.google.es/maps/dir/Palencia/41.6523,-4.7245/Madrid/@41.0,-4.0,9z/data=!3m1"
    )
    assert long_g.provider == "google_maps"
    assert long_g.origin == "Palencia"
    assert long_g.waypoints == ["41.6523,-4.7245"]
    assert long_g.destination == "Madrid"

    coords_only = parse_maps_route_url(
        "https://maps.google.com/maps/dir/41.995157,-4.544268/40.416782,-3.703507"
    )
    assert coords_only.origin == "41.995157,-4.544268"
    assert coords_only.destination == "40.416782,-3.703507"

    api_g = parse_maps_route_url(
        "https://www.google.com/maps/dir/?api=1&origin=Palencia&destination=Madrid&waypoints=Segovia"
    )
    assert api_g.provider == "google_maps"
    assert api_g.origin == "Palencia"
    assert api_g.destination == "Madrid"
    assert api_g.waypoints == ["Segovia"]

    apple_simple = parse_maps_route_url("https://maps.apple.com/?saddr=Palencia&daddr=Madrid")
    assert apple_simple.provider == "apple_maps"
    assert apple_simple.origin == "Palencia"
    assert apple_simple.destination == "Madrid"
    assert apple_simple.warnings == []

    apple_multi = parse_maps_route_url(
        "https://maps.apple.com/?saddr=Palencia&daddr=Valladolid+to:Madrid"
    )
    assert apple_multi.waypoints == ["Valladolid"]
    assert APPLE_MAPS_MULTISTOP_WARNING in apple_multi.warnings

    assert looks_like_maps_url("https://maps.app.goo.gl/xyz") is True
    assert looks_like_maps_url("http://127.0.0.1/bad") is True
    assert looks_like_maps_url("Palencia") is False
    assert looks_like_maps_url("41.9951,-4.5442") is False

    # Cobertura de validación borde adicional
    assert is_allowed_maps_host("   ") is False
    assert is_allowed_short_maps_host("localhost") is False
    assert is_allowed_short_maps_host("") is False
    for bad_edge in (
        f"https://www.google.com/maps/dir/A/{'B' * 4100}",
        "https://www.google.com/maps/dir/A/\x00B",
        "https://www.google.com:bad/maps/dir/A/B",
        "https:///maps/dir/A/B",
        "https://www.google.com/search?q=Madrid",
        "https://www.google.com/maps?saddr=Madrid",
        "https://www.google.com/maps/dir/SoloUno",
        "https://www.google.com/maps/place/Madrid",
    ):
        with pytest.raises(MapUrlParseError):
            parse_maps_route_url(bad_edge)


@pytest.mark.parametrize(
    "malicious_url",
    [
        "http://www.google.com/maps/dir/Madrid/Valencia",
        "file:///etc/passwd",
        "ftp://www.google.com/maps/dir/Madrid/Valencia",
        "javascript:alert(1)",
        "https://localhost/maps/dir/Madrid/Valencia",
        "https://sub.localhost/maps/dir/Madrid/Valencia",
        "https://metadata.internal/maps/dir/Madrid/Valencia",
        "https://127.0.0.1/maps/dir/Madrid/Valencia",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.1/maps/dir/Madrid/Valencia",
        "https://[::1]/maps/dir/Madrid/Valencia",
        "https://2130706433/maps/dir/Madrid/Valencia",
        "https://maps.google.com.evil.com/maps/dir/Madrid/Valencia",
        "https://evilmaps.apple.com/?saddr=Madrid&daddr=Valencia",
        "https://www.google.com@evil.com/maps/dir/Madrid/Valencia",
        "https://user:pass@www.google.com/maps/dir/Madrid/Valencia",
        "https://www.google.com:8443/maps/dir/Madrid/Valencia",
        "https://www.google.com\\evil.com/maps/dir/Madrid/Valencia",
        "https://goo.gl/evil",
    ],
)
def test_ssrf_and_host_spoofing_rejected_before_network(malicious_url: str) -> None:
    """Rechaza HTTP, IPs privadas/loopback, spoofing y credenciales sin hacer peticiones HTTP."""
    with pytest.raises(MapUrlParseError):
        parse_maps_route_url(malicious_url)

    called = False

    def fail_transport(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    with (
        httpx.Client(transport=httpx.MockTransport(fail_transport)) as client,
        pytest.raises(MapUrlParseError),
    ):
        resolve_short_maps_url(malicious_url, http_client=client)
    assert called is False


def test_short_url_resolver_chained_hops_and_hop_ssrf_guard() -> None:
    """Resuelve saltos encadenados válidos, corta >5 saltos y bloquea Location SSRF."""

    # 1. Cadena válida de 3 saltos dentro de la allowlist
    def chained_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://maps.app.goo.gl/step1":
            return httpx.Response(302, headers={"Location": "https://goo.gl/maps/step2"})
        if url == "https://goo.gl/maps/step2":
            return httpx.Response(
                302,
                headers={"Location": "https://www.google.com/maps/dir/Palencia/Madrid"},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(chained_handler)) as client:
        resolved = resolve_short_maps_url("https://maps.app.goo.gl/step1", http_client=client)
        assert resolved == "https://www.google.com/maps/dir/Palencia/Madrid"
        parsed = parse_maps_route_url(resolved)
        assert (parsed.origin, parsed.destination) == ("Palencia", "Madrid")

    # 2. Límite máximo de 5 saltos: 6 redirecciones -> MapUrlParseError
    hop_count = 0

    def loop_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hop_count
        hop_count += 1
        return httpx.Response(
            302,
            headers={"Location": f"https://maps.app.goo.gl/hop{hop_count}"},
        )

    with httpx.Client(transport=httpx.MockTransport(loop_handler)) as client:
        with pytest.raises(MapUrlParseError, match="máximo de 5"):
            resolve_short_maps_url("https://maps.app.goo.gl/hop0", http_client=client)
        assert hop_count == 5

    # 3. Redirección SSRF en Location: corta ANTES de contactar el destino malicioso
    for bad_location in (
        "http://169.254.169.254/latest/meta-data",
        "https://127.0.0.1/secret",
        "https://maps.google.com.evil.com/maps/dir/A/B",
        "https://evilmaps.apple.com/?saddr=A&daddr=B",
    ):
        contacted_hosts: list[str] = []

        def evil_redirect_handler(
            request: httpx.Request,
            target: str = bad_location,
            hosts: list[str] = contacted_hosts,
        ) -> httpx.Response:
            hosts.append(request.url.host)
            return httpx.Response(302, headers={"Location": target})

        with (
            httpx.Client(transport=httpx.MockTransport(evil_redirect_handler)) as client,
            pytest.raises(MapUrlParseError),
        ):
            resolve_short_maps_url("https://maps.app.goo.gl/evil", http_client=client)
        assert contacted_hosts == ["maps.app.goo.gl"]


def test_server_orchestrator_also_blocks_ssrf_redirect() -> None:
    """El orquestador del servidor bloquea redirects SSRF sin tocar red interna."""
    contacted_hosts: list[str] = []

    def bad_handler(request: httpx.Request) -> httpx.Response:
        contacted_hosts.append(request.url.host)
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/meta"})

    class _NoopValhalla:
        async def health(self) -> bool:
            return True

        async def base_route(self, points: list[GeoPoint]) -> ValhallaRouteSummary:
            raise AssertionError("No debía ejecutarse")

        async def sources_to_targets(
            self, sources: list[GeoPoint], targets: list[GeoPoint]
        ) -> list[ValhallaMatrixEntry]:
            raise AssertionError("No debía ejecutarse")

        async def route_with_fuel_stop(
            self, origin: GeoPoint, stop: GeoPoint, destination: GeoPoint
        ) -> ValhallaRouteSummary:
            raise AssertionError("No debía ejecutarse")

    async def _exercise() -> None:
        repo = InMemoryServerRepository()
        async with httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)) as http:
            orch = FuelRouteOrchestrator(
                repo=repo,
                valhalla=_NoopValhalla(),
                geocoder=GeocoderService(repo),
                http_client=http,
            )
            with pytest.raises(MapUrlParseError):
                await orch._resolve_maps_url("https://maps.app.goo.gl/ssrf")

    asyncio.run(_exercise())
    assert contacted_hosts == ["maps.app.goo.gl"]


def test_maps_url_imports_cleanly_without_circular_import() -> None:
    """Importar peseta_core.maps_url de forma aislada no provoca import circular."""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", "import peseta_core.maps_url; import peseta_core.fuel"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr


@given(host=st.text(min_size=0, max_size=80))
def test_prop_allowlist_hosts_never_accept_spoofs_or_ips(host: str) -> None:
    """Ningún host fuera del conjunto oficial exacto pasa is_allowed_maps_host."""
    normalized = host.strip().lower().rstrip(".")
    allowed = is_allowed_maps_host(host)
    assert allowed == (normalized in _ALLOWED_HOSTS)
    assert is_allowed_short_maps_host("goo.gl", "/search") is False
    assert is_allowed_short_maps_host("goo.gl", "/maps/abc") is True


@given(raw=st.text(min_size=0, max_size=120))
def test_prop_parse_maps_route_url_handles_arbitrary_inputs_safely(raw: str) -> None:
    """Entradas arbitrarias solo devuelven rutas de hosts permitidos o lanzan MapUrlParseError."""
    try:
        route = parse_maps_route_url(raw)
    except MapUrlParseError:
        return
    assert route.provider in {"google_maps", "apple_maps"}
    assert route.origin and route.destination
    validate_maps_url_security(raw)
