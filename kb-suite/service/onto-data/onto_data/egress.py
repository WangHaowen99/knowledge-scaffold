"""Where onto-data may connect (contract ontology-data/v1 §8 「出口」).

Only the host and port a connector names; never loopback, link-local (cloud metadata lives there),
unspecified or multicast addresses, nor the deployment network's CIDRs listed in ``ONTODATA_EGRESS_DENY``.
``ONTODATA_EGRESS_ALLOW`` lets named hosts or CIDRs through anyway (a demo database inside the deployment).
The name is resolved once and the connection goes to the checked address, so a second DNS answer cannot
point it elsewhere.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass

from onto_kit.errors import ApiError

from .config import split_list

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    address: str


def _networks(values: list[str]) -> list[IPNetwork]:
    nets = []
    for value in values:
        try:
            nets.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue
    return nets


def _unmapped(ip: IPAddress) -> IPAddress:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _always_refused(ip: IPAddress) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


@dataclass
class EgressPolicy:
    deny: list[IPNetwork]
    allow_nets: list[IPNetwork]
    allow_hosts: frozenset[str]

    @classmethod
    def from_settings(cls, deny: str, allow: str) -> "EgressPolicy":
        allow_items = split_list(allow)
        return cls(deny=_networks(split_list(deny)), allow_nets=_networks(allow_items),
                   allow_hosts=frozenset(item.lower() for item in allow_items))

    def _allowed(self, host: str, ip: IPAddress) -> bool:
        if host.lower() in self.allow_hosts:
            return True
        return any(ip in net for net in self.allow_nets)

    def check_address(self, host: str, address: str) -> None:
        ip = _unmapped(ipaddress.ip_address(address))
        if self._allowed(host, ip):
            return
        if _always_refused(ip):
            raise ApiError("forbidden", f"不允许连接本机或链路本地地址：{host}")
        if any(ip in net for net in self.deny):
            raise ApiError("forbidden", f"不允许连接部署网络内的地址：{host}")

    def resolve(self, host: str, port: int) -> Target:
        name = (host or "").strip()
        if not name or any(ch in name for ch in "/\\@"):
            raise ApiError("bad_request", "主机地址不合法")
        if not 0 < int(port) < 65536:
            raise ApiError("bad_request", "端口不合法")
        try:
            infos = socket.getaddrinfo(name, int(port), type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as exc:
            raise ApiError("bad_request", f"解析不了主机 {name}") from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
        if not addresses:
            raise ApiError("bad_request", f"解析不了主机 {name}")
        for address in addresses:
            self.check_address(name, address)
        return Target(host=name, port=int(port), address=addresses[0])
