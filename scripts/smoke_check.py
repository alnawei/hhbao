#!/usr/bin/env python3
"""Live HTTP smoke check for TG Hongbao 2.0 deployments."""

import argparse
import json
import sys
from typing import Any

import httpx

REQUIRED_PATH_PREFIXES = (
    "/api/v1/bots",
    "/api/v1/groups",
    "/api/v1/users",
    "/api/v1/points/grant",
    "/api/v1/points/deduct",
    "/api/v1/packets",
    "/api/v1/rounds",
    "/api/v1/staff",
    "/api/v1/invitations",
    "/api/v1/statistics/overview",
    "/api/v1/audit-logs",
    "/api/v1/admin/settings",
    "/api/v1/admin/tasks",
    "/api/v1/admin/alerts",
    "/webhooks/telegram/{bot_id}",
)

UNAUTH_401_ENDPOINTS = (
    "/api/v1/bots",
    "/api/v1/groups",
    "/api/v1/users",
    "/api/v1/packets",
    "/api/v1/rounds",
    "/api/v1/staff",
    "/api/v1/invitations",
    "/api/v1/statistics/overview",
    "/api/v1/audit-logs",
    "/api/v1/admin/settings",
    "/api/v1/admin/tasks",
    "/api/v1/admin/alerts",
)


def run_smoke_checks(
    *,
    base_url: str,
    expected_version: str = "1.0.0",
    api_key: str | None = None,
    operator_id: int | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/")
    results: dict[str, Any] = {"base_url": url, "checks": {}}
    failures: list[str] = []

    with httpx.Client(base_url=url, timeout=timeout) as client:
        # 1. /health
        r_health = client.get("/health")
        health_ok = r_health.status_code == 200 and r_health.json().get("status") == "ok"
        results["checks"]["health"] = {"status_code": r_health.status_code, "ok": health_ok}
        if not health_ok:
            failures.append(f"/health failed: {r_health.status_code} {r_health.text}")

        # 2. /ready
        r_ready = client.get("/ready")
        ready_body = r_ready.json() if r_ready.headers.get("content-type", "").startswith("application/json") else {}
        checks = ready_body.get("checks", {})
        ready_ok = (
            r_ready.status_code == 200
            and checks.get("database", {}).get("status") == "ok"
            and checks.get("redis", {}).get("status") == "ok"
        )
        results["checks"]["ready"] = {"status_code": r_ready.status_code, "ok": ready_ok, "deps": checks}
        if not ready_ok:
            failures.append(f"/ready failed: {r_ready.status_code} {r_ready.text}")

        # 3. /openapi.json
        r_openapi = client.get("/openapi.json")
        openapi_ok = False
        version_found = None
        missing_paths: list[str] = []
        if r_openapi.status_code == 200:
            spec = r_openapi.json()
            version_found = spec.get("info", {}).get("version")
            paths = set(spec.get("paths", {}).keys())
            missing_paths = [p for p in REQUIRED_PATH_PREFIXES if p not in paths]
            openapi_ok = version_found == expected_version and not missing_paths
        results["checks"]["openapi"] = {
            "status_code": r_openapi.status_code,
            "version": version_found,
            "expected_version": expected_version,
            "missing_paths": missing_paths,
            "ok": openapi_ok,
        }
        if not openapi_ok:
            failures.append(
                f"/openapi.json failed: status={r_openapi.status_code} version={version_found} missing={missing_paths}"
            )

        # 4. Unauthenticated 401 checks
        auth_results: dict[str, int] = {}
        for endpoint in UNAUTH_401_ENDPOINTS:
            resp = client.get(endpoint)
            auth_results[endpoint] = resp.status_code
            if resp.status_code != 401:
                failures.append(f"Expected 401 without X-API-Key on {endpoint}, got {resp.status_code}")
        results["checks"]["unauth_401"] = {
            "endpoints": auth_results,
            "ok": all(code == 401 for code in auth_results.values()),
        }

        # 5. Optional authenticated ledger reconciliation
        if api_key and operator_id is not None:
            r_rec = client.get(
                "/api/v1/statistics/reconciliation",
                headers={"X-API-Key": api_key, "X-Operator-User-Id": str(operator_id)},
            )
            rec_body = r_rec.json() if r_rec.headers.get("content-type", "").startswith("application/json") else {}
            rec_ok = r_rec.status_code == 200 and rec_body.get("is_consistent") is True
            results["checks"]["reconciliation"] = {
                "status_code": r_rec.status_code,
                "is_consistent": rec_body.get("is_consistent"),
                "issue_count": len(rec_body.get("issues", [])),
                "ok": rec_ok,
            }
            if not rec_ok:
                failures.append(f"reconciliation failed: {r_rec.status_code} {r_rec.text}")

    results["ok"] = not failures
    results["failures"] = failures
    return results


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run live HTTP smoke checks against TG Hongbao 2.0.")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--expected-version", default="1.0.0")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--operator-id", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=10.0)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    result = run_smoke_checks(
        base_url=args.base_url,
        expected_version=args.expected_version,
        api_key=args.api_key,
        operator_id=args.operator_id,
        timeout=args.timeout,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
