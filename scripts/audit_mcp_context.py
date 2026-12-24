"""Auditoría reproducible de contexto (tokens), MCP, describe y accesibilidad CLI."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PESETA_BIN = str(_REPO_ROOT / ".venv" / "bin" / "peseta")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")

_DEMO_TOOL_CALLS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("simulate_electricity_20td", {"demo": True}),
    ("simulate_gas_tur", {"demo": True}),
    ("compare_heating_systems", {"demo": True}),
    ("optimize_fuel_route", {"demo": True}),
    ("find_nearby_fuel", {"demo": True}),
    ("optimize_ev_route", {"demo": True}),
    ("optimize_telco_bundle", {"demo": True}),
    ("audit_insurance_policies", {"demo": True}),
    ("compare_insurance_renewals", {"demo": True}),
    ("analyze_insurance_deductible", {"demo": True}),
    ("analyze_mortgage_bonuses", {"demo": True}),
    ("simulate_mortgage_prepayment", {"demo": True}),
    ("compare_mortgage_switch", {"demo": True}),
    ("generate_executive_report", {"demo": True}),
    ("get_user_profile", {}),
)

_DESCRIBE_COMMANDS: tuple[str, ...] = (
    "luz",
    "gas",
    "gas calefaccion",
    "ruta",
    "ruta cerca",
    "telco",
    "seguros",
    "seguros franquicia",
    "hipoteca",
    "informe",
    "perfil",
)

_A11Y_COMMANDS: tuple[tuple[str, list[str]], ...] = (
    ("luz --demo", ["luz", "--demo"]),
    ("gas --demo", ["gas", "--demo"]),
    ("gas calefaccion --demo", ["gas", "calefaccion", "--demo"]),
    ("ruta --demo", ["ruta", "--demo"]),
    ("ruta cerca --demo", ["ruta", "cerca", "--demo"]),
    ("telco --demo", ["telco", "--demo"]),
    ("seguros --demo", ["seguros", "--demo"]),
    ("seguros franquicia --demo", ["seguros", "franquicia", "--demo"]),
    ("hipoteca bonificaciones --demo", ["hipoteca", "bonificaciones", "--demo"]),
    ("informe --demo", ["informe", "--demo"]),
    ("perfil mostrar", ["perfil", "mostrar"]),
)


def _est_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def _isolated_env(tmp_home: Path, *, no_color: bool = False, columns: int = 80) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_home),
        "XDG_DATA_HOME": str(tmp_home / ".local" / "share"),
        "XDG_CACHE_HOME": str(tmp_home / ".cache"),
        "XDG_CONFIG_HOME": str(tmp_home / ".config"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUTF8": "1",
        "COLUMNS": str(columns),
    }
    if no_color:
        env["NO_COLOR"] = "1"
    return env


def _send_rpc(
    proc: subprocess.Popen[str],
    msg: dict[str, Any],
    *,
    expect_response: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    if not expect_response:
        return None, ""
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError(f"EOF inesperado esperando respuesta a {msg.get('method')}")
    return json.loads(line), line.rstrip("\n")


def _audit_mcp(tmp_home: Path) -> dict[str, Any]:
    env = _isolated_env(tmp_home)
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [_PESETA_BIN, "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(_REPO_ROOT),
    )
    try:
        init_resp, init_raw = _send_rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "audit-mcp-context", "version": "1.0"},
                },
            },
        )
        init_ms = (time.perf_counter() - t0) * 1000.0
        _send_rpc(
            proc,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            expect_response=False,
        )
        tools_resp, tools_raw = _send_rpc(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        tools_list_ms = (time.perf_counter() - t0) * 1000.0

        assert init_resp is not None
        assert tools_resp is not None
        init_result = init_resp.get("result", {})
        instructions = str(init_result.get("instructions") or "")
        tools = list(tools_resp.get("result", {}).get("tools", []))

        per_tool: list[dict[str, Any]] = []
        annotated_count = 0
        tool_supports_detail: dict[str, bool] = {}
        for tool in tools:
            raw_t = json.dumps(tool, ensure_ascii=False, separators=(",", ":"))
            anns = tool.get("annotations")
            has_ann = isinstance(anns, dict) and bool(anns)
            if has_ann:
                annotated_count += 1
            props = (tool.get("inputSchema") or {}).get("properties") or {}
            tool_supports_detail[str(tool["name"])] = "detail_level" in props
            per_tool.append(
                {
                    "name": tool["name"],
                    "bytes": len(raw_t.encode("utf-8")),
                    "tokens_est": _est_tokens(raw_t),
                    "has_annotations": has_ann,
                    "has_output_schema": "outputSchema" in tool,
                    "supports_detail_level": tool_supports_detail[str(tool["name"])],
                }
            )
        per_tool.sort(key=lambda item: item["bytes"], reverse=True)

        prompts_resp, prompts_raw = _send_rpc(
            proc,
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}},
        )
        assert prompts_resp is not None
        prompts_list = list(prompts_resp.get("result", {}).get("prompts", []))

        demo_calls: list[dict[str, Any]] = []
        full_calls: list[dict[str, Any]] = []
        rpc_id = 10
        for name, base_args in _DEMO_TOOL_CALLS:
            resp, raw = _send_rpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": base_args},
                },
            )
            rpc_id += 1
            assert resp is not None
            demo_calls.append(
                {
                    "name": name,
                    "wire_bytes": len(raw.encode("utf-8")),
                    "wire_tokens_est": _est_tokens(raw),
                    "has_structured_content": "structuredContent" in (resp.get("result") or {}),
                    "is_error": bool((resp.get("result") or {}).get("isError", False)),
                }
            )
            if tool_supports_detail.get(name):
                full_args = {**base_args, "detail_level": "full"}
                f_resp, f_raw = _send_rpc(
                    proc,
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": full_args},
                    },
                )
                rpc_id += 1
                assert f_resp is not None
                full_calls.append(
                    {
                        "name": name,
                        "wire_bytes": len(f_raw.encode("utf-8")),
                        "wire_tokens_est": _est_tokens(f_raw),
                    }
                )

        if proc.stdin is not None:
            proc.stdin.close()
        rc = proc.wait(timeout=10)
        stderr_out = proc.stderr.read() if proc.stderr is not None else ""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    total_demo_bytes = sum(c["wire_bytes"] for c in demo_calls)
    total_demo_tok = sum(c["wire_tokens_est"] for c in demo_calls)
    total_full_bytes = sum(c["wire_bytes"] for c in full_calls)
    total_full_tok = sum(c["wire_tokens_est"] for c in full_calls)

    db_path = tmp_home / ".local" / "share" / "peseta" / "peseta.db"
    return {
        "initialize_ms": round(init_ms, 1),
        "tools_list_ms": round(tools_list_ms, 1),
        "server_version": (init_result.get("serverInfo") or {}).get("version"),
        "initialize_bytes": len(init_raw.encode("utf-8")),
        "instructions_present": bool(instructions),
        "instructions_bytes": len(instructions.encode("utf-8")),
        "instructions_tokens_est": _est_tokens(instructions),
        "tools_count": len(tools),
        "tools_annotated_count": annotated_count,
        "tools_list_bytes": len(tools_raw.encode("utf-8")),
        "tools_list_tokens_est": _est_tokens(tools_raw),
        "tools_breakdown": per_tool,
        "prompts_count": len(prompts_list),
        "prompts_names": [p.get("name") for p in prompts_list],
        "prompts_list_bytes": len(prompts_raw.encode("utf-8")),
        "prompts_list_tokens_est": _est_tokens(prompts_raw),
        "demo_calls": demo_calls,
        "demo_total_bytes": total_demo_bytes,
        "demo_avg_bytes": round(total_demo_bytes / max(len(demo_calls), 1)),
        "demo_total_tokens_est": total_demo_tok,
        "demo_avg_tokens_est": round(total_demo_tok / max(len(demo_calls), 1)),
        "full_calls": full_calls,
        "full_total_bytes": total_full_bytes,
        "full_total_tokens_est": total_full_tok,
        "exit_code": rc,
        "stderr_bytes": len(stderr_out.encode("utf-8")),
        "db_bytes": db_path.stat().st_size if db_path.exists() else 0,
    }


def _audit_describe(tmp_home: Path) -> dict[str, Any]:
    env = _isolated_env(tmp_home, no_color=True)
    idx_proc = subprocess.run(
        [_PESETA_BIN, "describe", "--json"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_REPO_ROOT),
        check=False,
    )
    help_res = subprocess.run(
        [_PESETA_BIN, "describe", "--help"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_REPO_ROOT),
        check=False,
    )
    has_compact = "--compact" in help_res.stdout

    commands: list[dict[str, Any]] = []
    for cmd in _DESCRIBE_COMMANDS:
        res = subprocess.run(
            [_PESETA_BIN, "describe", cmd, "--json"],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(_REPO_ROOT),
            check=False,
        )
        entry: dict[str, Any] = {
            "command": cmd,
            "bytes": len(res.stdout.encode("utf-8")),
            "tokens_est": _est_tokens(res.stdout),
        }
        if has_compact:
            c_res = subprocess.run(
                [_PESETA_BIN, "describe", cmd, "--json", "--compact"],
                capture_output=True,
                text=True,
                env=env,
                cwd=str(_REPO_ROOT),
                check=False,
            )
            entry["compact_bytes"] = len(c_res.stdout.encode("utf-8"))
            entry["compact_tokens_est"] = _est_tokens(c_res.stdout)
        commands.append(entry)

    return {
        "has_compact_flag": has_compact,
        "index_bytes": len(idx_proc.stdout.encode("utf-8")),
        "index_tokens_est": _est_tokens(idx_proc.stdout),
        "commands": commands,
    }


def _audit_cli_a11y(tmp_home: Path) -> list[dict[str, Any]]:
    env = _isolated_env(tmp_home, no_color=True, columns=80)
    results: list[dict[str, Any]] = []
    for label, args in _A11Y_COMMANDS:
        res = subprocess.run(
            [_PESETA_BIN, *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(_REPO_ROOT),
            check=False,
        )
        combined = res.stdout + res.stderr
        ansi_count = len(_ANSI_RE.findall(combined))
        ellipsis_count = combined.count("…")
        max_col = max((len(line) for line in res.stdout.splitlines()), default=0)
        results.append(
            {
                "command": label,
                "exit_code": res.returncode,
                "ansi_escapes": ansi_count,
                "ellipsis_count": ellipsis_count,
                "max_col": max_col,
                "stdout_bytes": len(res.stdout.encode("utf-8")),
            }
        )
    return results


def _audit_cold_start(tmp_home: Path) -> dict[str, float]:
    env = _isolated_env(tmp_home, no_color=True)
    timings: dict[str, float] = {}
    for flag in ("--version", "--help"):
        samples: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            subprocess.run(
                [_PESETA_BIN, flag],
                capture_output=True,
                env=env,
                cwd=str(_REPO_ROOT),
                check=True,
            )
            samples.append((time.perf_counter() - t0) * 1000.0)
        key = flag.lstrip("-") + "_median_ms"
        timings[key] = round(statistics.median(samples), 1)
    return timings


def _print_human(report: dict[str, Any]) -> None:
    mcp = report["mcp"]
    desc = report["describe"]
    cs = report["cold_start"]
    print("=== peseta MCP, Context & Accessibility Audit ===")
    print(f"MCP initialize: {mcp['initialize_ms']} ms | tools/list: {mcp['tools_list_ms']} ms")
    print(
        f"Server v{mcp['server_version']} | instructions: {mcp['instructions_present']} "
        f"({mcp['instructions_bytes']} B / ~{mcp['instructions_tokens_est']} tok)"
    )
    print(
        f"tools/list: {mcp['tools_count']} tools, {mcp['tools_annotated_count']} annotated, "
        f"{mcp['tools_list_bytes']} B (~{mcp['tools_list_tokens_est']} tok)"
    )
    print(
        f"prompts/list: {mcp['prompts_count']} prompts "
        f"({mcp['prompts_list_bytes']} B / ~{mcp['prompts_list_tokens_est']} tok)"
    )
    print(
        f"MCP demo calls ({len(mcp['demo_calls'])}): total {mcp['demo_total_bytes']} B "
        f"(~{mcp['demo_total_tokens_est']} tok), avg {mcp['demo_avg_bytes']} B "
        f"(~{mcp['demo_avg_tokens_est']} tok/call)"
    )
    if mcp["full_calls"]:
        print(
            f"MCP full calls ({len(mcp['full_calls'])}): total {mcp['full_total_bytes']} B "
            f"(~{mcp['full_total_tokens_est']} tok)"
        )
    print(f"peseta.db: {mcp['db_bytes']} B | stdio rc={mcp['exit_code']}")
    print(
        f"describe index: {desc['index_bytes']} B (~{desc['index_tokens_est']} tok) | "
        f"--compact: {desc['has_compact_flag']}"
    )
    for row in desc["commands"]:
        c_info = (
            f" | compact={row['compact_bytes']} B (~{row['compact_tokens_est']} tok)"
            if "compact_bytes" in row
            else ""
        )
        print(
            f"  describe {row['command']:<12}: "
            f"{row['bytes']:>6} B (~{row['tokens_est']} tok){c_info}"
        )
    print(
        f"CLI cold-start (median of 5): --version={cs['version_median_ms']} ms | "
        f"--help={cs['help_median_ms']} ms"
    )
    print("CLI a11y (NO_COLOR=1, COLUMNS=80):")
    for row in report["cli_a11y"]:
        print(
            f"  {row['command']:<32} rc={row['exit_code']} "
            f"ansi={row['ansi_escapes']} ellip={row['ellipsis_count']} max_col={row['max_col']}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emite el informe en JSON.")
    args = parser.parse_args()

    tmp_home = Path(tempfile.mkdtemp(prefix="peseta-audit-"))
    try:
        report = {
            "mcp": _audit_mcp(tmp_home),
            "describe": _audit_describe(tmp_home),
            "cli_a11y": _audit_cli_a11y(tmp_home),
            "cold_start": _audit_cold_start(tmp_home),
        }
    finally:
        shutil.rmtree(tmp_home, ignore_errors=True)

    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        _print_human(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
