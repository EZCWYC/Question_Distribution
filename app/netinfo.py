"""扫描本机内网 IPv4 地址，用于确定客户端要连接的服务端地址。"""
from __future__ import annotations

import ipaddress
import socket


def _is_private_v4(text: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        return False
    if not addr.is_private:
        return False
    # 198.18.0.0/15 常被代理软件的 TUN 网卡占用，不属于真实局域网
    if addr in ipaddress.IPv4Network("198.18.0.0/15"):
        return False
    return True


def _rank(ip: str) -> int:
    """越小越优先：192.168.x.x > 10.x.x.x > 172.16-31.x.x > 其他私网。"""
    addr = ipaddress.IPv4Address(ip)
    if addr in ipaddress.IPv4Network("192.168.0.0/16"):
        return 0
    if addr in ipaddress.IPv4Network("10.0.0.0/8"):
        return 1
    if addr in ipaddress.IPv4Network("172.16.0.0/12"):
        return 2
    return 3


def default_route_ip() -> str | None:
    """通过 UDP 套接字获取默认路由使用的本机 IP（不会真正发包）。"""
    found: list[str] = []
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1), ("192.168.1.1", 80)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(0.2)
            s.connect(target)
            found.append(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    for ip in found:
        if _is_private_v4(ip):
            return ip
    return None


def hostname_ips() -> list[str]:
    result: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return result
    for info in infos:
        try:
            ip = info[4][0]
        except (IndexError, TypeError):
            continue
        if isinstance(ip, str):
            result.append(ip)
    return result


def scan_lan_ips() -> list[str]:
    """返回候选的内网 IP 列表（按推荐程度排序）。没有可用内网地址时回退到 127.0.0.1。"""
    primary = default_route_ip()
    candidates: list[str] = []
    if primary:
        candidates.append(primary)
    candidates.extend(hostname_ips())

    private: list[str] = []
    seen: set[str] = set()
    for ip in candidates:
        if ip in seen or not _is_private_v4(ip):
            continue
        seen.add(ip)
        private.append(ip)

    # 默认路由 IP 优先，其余按网段排序
    private.sort(key=lambda ip: (0 if ip == primary else 1, _rank(ip), ip))
    if private:
        return private
    return ["127.0.0.1"]
