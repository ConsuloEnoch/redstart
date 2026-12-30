"""Opt-in Windows route for official Bailian and MinerU HTTPS services.

Only the underlying TCP socket changes. The pool and TLS stack retain the
original hostname, SNI, CA verification and the HTTP Host header.
"""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import struct
import subprocess
import threading
import time
from urllib.parse import urlsplit

import requests
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from .contracts import ModelError

_OFFICIAL = re.compile(
    r"(?:dashscope(?:-intl)?|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"\.(?:cn-beijing|ap-southeast-1)\.maas)\.aliyuncs\.com"
)
_MINERU_API = "mineru.net"
# Exact v4 origins documented at https://mineru.net/doc/docs/. Do not allow
# arbitrary OSS buckets, CDN hosts, or an upload to the download origin.
_MINERU_RESOURCES = {
    "PUT": "mineru.oss-cn-shanghai.aliyuncs.com",
    "GET": "cdn-mineru.openxlab.org.cn",
}
# The query is constant. No URL, DNS result or other service data enters a shell.
_INTERFACE_QUERY = """
$ErrorActionPreference='Stop'
$physical=Get-NetAdapter -Physical | Where-Object Status -eq 'Up' | Select-Object -ExpandProperty InterfaceIndex
$route=Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' |
    Where-Object { $_.InterfaceIndex -in $physical -and $_.NextHop -ne '0.0.0.0' } |
    Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
if ($route) { $route.InterfaceIndex }
"""
_cache = {}
_lock = threading.Lock()


class DirectRouteError(ModelError):
    """Network selection or DNS failed before connecting to the provider."""


def _official_https(url: str, label: str, *, signed=False):
    if (not isinstance(url, str) or len(url) > (16384 if signed else 4096) or
            re.search(r"[\s\x00-\x1f\x7f\\#]", url) or (not signed and "?" in url)):
        raise ModelError(f"{label}直连需要有效的官方 HTTPS 地址。")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        raise ModelError(f"{label}直连地址格式无效。") from None
    if parsed.scheme != "https" or not host or parsed.netloc.lower() not in {host, host + ":443"}:
        raise ModelError(f"{label}直连仅支持官方 HTTPS 主机和 443 端口。")
    return parsed


def official_host(url: str) -> str:
    host = _official_https(url, "百炼").hostname
    if not _OFFICIAL.fullmatch(host):
        raise ModelError("百炼直连仅支持北京、新加坡的官方 HTTPS 主机和 443 端口。")
    return host


def mineru_host(url: str) -> str:
    """Validate a configured API root, never a signed object URL."""
    parsed = _official_https(url, "MinerU")
    if parsed.hostname != _MINERU_API or parsed.path not in {"", "/", "/api/v4", "/api/v4/"}:
        raise ModelError("MinerU 直连仅支持 https://mineru.net/api/v4 官方接口。")
    return _MINERU_API


def validate_mineru_request(method: str, url: str, *, authenticated: bool):
    parsed = _official_https(url, "MinerU", signed=not authenticated)
    if authenticated:
        if parsed.hostname == _MINERU_API and (
            (method == "POST" and parsed.path == "/api/v4/file-urls/batch") or
            (method == "GET" and re.fullmatch(r"/api/v4/extract-results/batch/[^/]+", parsed.path))
        ):
            return
        raise ModelError("MinerU 直连目标与官方 API 不符。")
    if parsed.hostname != _MINERU_RESOURCES.get(method) or parsed.path in {"", "/"}:
        raise ModelError("MinerU 直连不支持该上传或下载目标，未传输资源。")


def _allowed_host(host: str) -> bool:
    return bool(_OFFICIAL.fullmatch(host) or host == _MINERU_API or host in _MINERU_RESOURCES.values())


def _physical_interface() -> int:
    if os.name != "nt":
        raise ModelError("模型直连仅适用于 Windows。")
    # Resolve the inbox PowerShell by absolute path. Do not pass the parent
    # process's API key variables to the route query.
    import ctypes
    system = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system)):
        raise ModelError("无法定位 Windows 系统目录。")
    exe = Path(system.value) / "WindowsPowerShell/v1.0/powershell.exe"
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE",
                                      "LOCALAPPDATA", "APPDATA", "ProgramFiles") if k in os.environ}
    try:
        raw = subprocess.check_output(
            [str(exe), "-NoProfile", "-NonInteractive", "-Command", _INTERFACE_QUERY],
            cwd=system.value, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=6,
        ).strip()
        if raw.isdigit() and 0 < int(raw) < 2**32:
            return int(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise ModelError("未找到可用的实体网卡，请检查 Windows 网络连接或关闭直连。")


def _resolve(host: str) -> tuple[list[str], int]:
    """Use AliDNS over verified HTTPS in an isolated, unauthenticated session."""
    if not _allowed_host(host):
        raise ModelError("仅允许解析受支持的官方域名。")
    addresses = []
    ttl = 60
    try:
        with requests.Session() as dns:
            dns.trust_env = False
            with dns.get("https://223.5.5.5/resolve", params={"name": host, "type": "A"},
                         stream=True, timeout=(3, 3), allow_redirects=False, verify=True) as response:
                if response.status_code != 200:
                    raise ValueError()
                data = bytearray()
                for block in response.iter_content(8192):
                    data.extend(block)
                    if len(data) > 65536:
                        raise ValueError()
                result = json.loads(data)
        if result.get("Status") != 0:
            raise ValueError()
        for entry in result.get("Answer", []):
            if entry.get("type") != 1:
                continue
            address = ipaddress.IPv4Address(entry["data"])
            if address.is_global and not address.is_multicast and not address.is_reserved:
                addresses.append(str(address))
                ttl = min(ttl, max(0, int(entry.get("TTL", 0))))
    except (requests.RequestException, TypeError, ValueError, KeyError, AttributeError, OSError):
        raise ModelError("阿里公共 DNS 解析失败，请检查网络后重试或关闭直连。") from None
    if not addresses:
        raise ModelError("直连域名没有可用的公网地址，请核对服务地址与网络。")
    return list(dict.fromkeys(addresses)), ttl


def forget(host: str):
    with _lock:
        _cache.pop(host, None)


def _route(host: str):
    if not _allowed_host(host):
        raise ModelError("仅允许连接受支持的官方域名。")
    with _lock:
        cached = _cache.get(host)
        if cached and cached[0] > time.monotonic():
            return cached[1:]
    try:
        index = _physical_interface()
        addresses, ttl = _resolve(host)
    except ModelError as exc:
        raise DirectRouteError(str(exc)) from None
    with _lock:
        if len(_cache) >= 16:
            _cache.pop(next(iter(_cache)))
        _cache[host] = (time.monotonic() + ttl, index, addresses)
    return index, addresses


class DirectConnection(HTTPSConnection):
    def _new_conn(self):
        if not _allowed_host(self.host) or self.port != 443 or self.proxy is not None:
            raise ModelError("模型直连目标无效。")
        deadline = time.monotonic() + min(10, self.timeout or 10)
        index, addresses = _route(self.host)
        for address in addresses[:2]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # Windows IP_UNICAST_IF takes an interface index in network byte order.
                sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), struct.pack("!I", index))
                for opt in self.socket_options or ():
                    sock.setsockopt(*opt)
                sock.settimeout(min(4, remaining))
                sock.connect((address, 443))
                sock.settimeout(max(0.1, deadline - time.monotonic()))
                return sock
            except OSError:
                sock.close()
        forget(self.host)
        if time.monotonic() >= deadline:
            raise ConnectTimeoutError(self, "模型直连超时。")
        raise NewConnectionError(self, "无法通过实体网卡连接模型服务。")


class _DirectPool(HTTPSConnectionPool):
    ConnectionCls = DirectConnection


class DirectAdapter(requests.adapters.HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        # Never mutate urllib3's global pool class mapping.
        manager = self.poolmanager
        manager.pool_classes_by_scheme = {**manager.pool_classes_by_scheme, "https": _DirectPool}


def ca_bundle():
    return os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or requests.certs.where()


def _probe(host: str):
    """No model request or credential lookup. Use the same route and TLS as the adapter."""
    forget(host)
    ca = ca_bundle()
    conn = DirectConnection(host, port=443, timeout=10, cert_reqs=ssl.CERT_REQUIRED,
                            ca_cert_dir=ca if os.path.isdir(ca) else None,
                            ca_certs=None if os.path.isdir(ca) else ca)
    try:
        conn.connect()
        if not conn.is_verified:
            raise ssl.SSLCertVerificationError()
        return {"ok": True, "message": "直连与证书验证通过。尚未测试模型和密钥。"}
    except ModelError as exc:
        reason = str(exc)
    except ssl.SSLCertVerificationError:
        reason = "直连证书验证失败，请核对服务地址、系统时间和证书信任设置。"
    except (OSError, NewConnectionError, ConnectTimeoutError):
        reason = "直连未成功，请检查实体网络和服务地址。"
    finally:
        conn.close()
    forget(host)
    return {"ok": False, "message": reason}


def check_direct(url: str):
    return _probe(official_host(url))


def check_mineru_direct(url: str):
    for label, host in (("API", mineru_host(url)), ("上传", _MINERU_RESOURCES["PUT"])):
        result = _probe(host)
        if not result["ok"]:
            return {"ok": False, "message": f"MinerU {label}主机：{result['message']}"}
    return {"ok": True, "message": "MinerU API 和上传主机直连与证书验证通过。尚未测试下载、模型和凭据。"}
