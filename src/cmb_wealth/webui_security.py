"""HTTP security boundary for the CMB Wealth Analysis WebUI."""

from __future__ import annotations

import hmac
import ipaddress
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def header_values(headers: Any, name: str) -> list[str]:
    values = headers.get_all(name) if hasattr(headers, "get_all") else None
    if values is None:
        value = headers.get(name) if hasattr(headers, "get") else None
        values = [] if value is None else [value]
    return [str(value) for value in values]


def normalize_host(value: str) -> str:
    candidate = str(value or "").strip().rstrip(".").lower()
    if not candidate or len(candidate) > 253:
        raise ValueError("invalid host")
    try:
        return ipaddress.ip_address(candidate).compressed.lower()
    except ValueError:
        labels = candidate.split(".")
        if any(not HOST_LABEL_RE.fullmatch(label) for label in labels):
            raise ValueError("invalid host") from None
        return candidate


def parse_authority(value: str, default_port: int) -> tuple[str, int]:
    raw = str(value or "")
    if not raw or any(ord(char) <= 32 or ord(char) == 127 for char in raw):
        raise ValueError("malformed Host header")
    if any(char in raw for char in "@/\\?#,"):
        raise ValueError("malformed Host header")

    host_text = ""
    port: int | None = None
    if raw.startswith("["):
        close = raw.find("]")
        if close <= 1:
            raise ValueError("malformed Host header")
        host_text = raw[1:close]
        suffix = raw[close + 1 :]
        try:
            if ipaddress.ip_address(host_text).version != 6:
                raise ValueError("brackets require IPv6")
        except ValueError as exc:
            raise ValueError("malformed Host header") from exc
        if suffix:
            if not suffix.startswith(":") or not suffix[1:].isdigit():
                raise ValueError("malformed Host header")
            port = int(suffix[1:])
    else:
        if raw.count(":") > 1:
            raise ValueError("unbracketed IPv6 Host header")
        if ":" in raw:
            host_text, port_text = raw.rsplit(":", 1)
            if not port_text.isdigit():
                raise ValueError("malformed Host port")
            port = int(port_text)
        else:
            host_text = raw

    effective_port = int(port if port is not None else default_port)
    if not 1 <= effective_port <= 65535:
        raise ValueError("invalid Host port")
    return normalize_host(host_text), effective_port


def normalize_allowed_hosts(values: Iterable[str]) -> set[str]:
    return {normalize_host(value) for value in values if str(value).strip()}


def validate_host_headers(
    headers: Any,
    *,
    allowed_hosts: set[str],
    server_port: int,
) -> tuple[str, int]:
    values = header_values(headers, "Host")
    if len(values) != 1:
        raise ValueError("exactly one Host header is required")
    authority = parse_authority(values[0], server_port)
    if authority[1] != server_port:
        raise ValueError("Host port does not match the service port")
    if authority[0] not in allowed_hosts:
        raise PermissionError("Host is outside the configured WebUI boundary")
    return authority


def validate_origin_headers(
    headers: Any,
    *,
    request_authority: tuple[str, int],
    expected_scheme: str = "http",
    required: bool = False,
) -> None:
    values = header_values(headers, "Origin")
    if not values:
        if required:
            raise PermissionError("exactly one Origin header is required")
        return
    if len(values) != 1:
        raise PermissionError("exactly one Origin header is allowed")
    raw = values[0]
    if not raw or any(ord(char) <= 32 or ord(char) == 127 for char in raw):
        raise PermissionError("invalid Origin header")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise PermissionError("invalid Origin header") from exc
    if (
        parsed.scheme != expected_scheme
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname is None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise PermissionError("invalid Origin header")
    origin_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
    if (normalize_host(parsed.hostname), origin_port) != request_authority:
        raise PermissionError("Origin does not match Host")


def validate_mutation_headers(
    headers: Any,
    *,
    request_authority: tuple[str, int],
    expected_scheme: str = "http",
) -> None:
    custom = header_values(headers, "X-PUI-Request")
    if len(custom) != 1 or not hmac.compare_digest(custom[0], "1"):
        raise PermissionError("X-PUI-Request: 1 is required")

    content_types = header_values(headers, "Content-Type")
    if len(content_types) != 1:
        raise PermissionError("exactly one Content-Type header is required")
    media_type = content_types[0].split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise PermissionError("mutations require application/json")

    fetch_sites = header_values(headers, "Sec-Fetch-Site")
    if len(fetch_sites) > 1 or (
        fetch_sites and fetch_sites[0].strip().lower() != "same-origin"
    ):
        raise PermissionError("cross-site mutations are forbidden")

    validate_origin_headers(
        headers,
        request_authority=request_authority,
        expected_scheme=expected_scheme,
        required=True,
    )


def security_response_headers(kit_version: str) -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'; object-src 'none'"
        ),
        "Cross-Origin-Opener-Policy": "same-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "X-Personal-WebUI-Kit": kit_version,
    }
