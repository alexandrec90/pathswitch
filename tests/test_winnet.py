import pytest

from pathswitch import winnet

# Captured from `netsh interface ipv4 show config` on the gaming PC (2026-12-13), with the
# phone hotspot off: Wi-Fi keeps a stale gateway but has no address.
CONFIG = """
Configuration for interface "Tailscale"
    DHCP enabled:                         No
    IP Address:                           100.100.229.119
    Subnet Prefix:                        100.100.229.119/32 (mask 255.255.255.255)
    InterfaceMetric:                      5

Configuration for interface "pathswitch"
    DHCP enabled:                         No
    IP Address:                           10.66.0.2
    Subnet Prefix:                        10.66.0.2/32 (mask 255.255.255.255)
    InterfaceMetric:                      5

Configuration for interface "Ethernet"
    DHCP enabled:                         Yes
    IP Address:                           192.168.0.246
    Subnet Prefix:                        192.168.0.0/24 (mask 255.255.255.0)
    Default Gateway:                      192.168.0.1
    Gateway Metric:                       0
    InterfaceMetric:                      25
    DNS servers configured through DHCP:  1.1.1.1
                                          1.0.0.1

Configuration for interface "Wi-Fi"
    DHCP enabled:                         Yes
    Default Gateway:                      10.182.250.225
    Gateway Metric:                       0
    InterfaceMetric:                      55

Configuration for interface "vEthernet (WSL (Hyper-V firewall))"
    DHCP enabled:                         No
    IP Address:                           172.22.112.1
    Subnet Prefix:                        172.22.112.0/20 (mask 255.255.240.0)
    InterfaceMetric:                      5000
"""

INTERFACES = """
Idx     Met         MTU          State                Name
---  ----------  ----------  ------------  ---------------------------
  1          75  4294967295  connected     Loopback Pseudo-Interface 1
  4           5        1280  connected     Tailscale
 13          55        1500  disconnected  Wi-Fi
 52           5        1380  connected     pathswitch
  7          25        1500  connected     Ethernet
 44        5000        1500  connected     vEthernet (WSL (Hyper-V firewall))
"""


def cfg(ip, gw, subnet="10.0.0.0/24", metric=25):
    return winnet.IfaceConfig(ip=ip, subnet=subnet, gateway=gw, metric=metric)


def test_parse_config_reads_every_interface():
    c = winnet.parse_netsh_config(CONFIG)
    assert c["Ethernet"] == winnet.IfaceConfig(
        ip="192.168.0.246", subnet="192.168.0.0/24", gateway="192.168.0.1", metric=25
    )
    assert c["Wi-Fi"].ip is None
    assert c["Wi-Fi"].gateway == "10.182.250.225"
    assert c["Tailscale"].gateway is None
    assert c["vEthernet (WSL (Hyper-V firewall))"].metric == 5000


def test_parse_config_adds_gateway_metric():
    text = (
        'Configuration for interface "X"\n    IP Address: 10.1.1.2\n'
        "    Default Gateway: 10.1.1.1\n    Gateway Metric: 10\n    InterfaceMetric: 35\n"
    )
    assert winnet.parse_netsh_config(text)["X"].metric == 45


def test_parse_config_empty():
    assert winnet.parse_netsh_config("") == {}


def test_parse_interfaces():
    i = winnet.parse_netsh_interfaces(INTERFACES)
    assert i["Ethernet"] == (7, True)
    assert i["Wi-Fi"] == (13, False)
    assert i["vEthernet (WSL (Hyper-V firewall))"] == (44, True)


def test_usable_paths_from_real_capture_is_ethernet_only():
    paths = winnet.usable_paths(
        winnet.parse_netsh_config(CONFIG), winnet.parse_netsh_interfaces(INTERFACES), {"pathswitch"}
    )
    assert paths == [winnet.NetPath("Ethernet", 7, "192.168.0.246", "192.168.0.1", 25)]


def test_usable_paths_orders_by_metric_any_names():
    configs = {
        "Hotel Wi-Fi": cfg("10.20.0.5", "10.20.0.1", "10.20.0.0/22", 55),
        "Phone USB": cfg("192.168.42.10", "192.168.42.129", "192.168.42.0/24", 25),
    }
    ifaces = {"Hotel Wi-Fi": (13, True), "Phone USB": (21, True)}
    assert [p.name for p in winnet.usable_paths(configs, ifaces)] == ["Phone USB", "Hotel Wi-Fi"]


@pytest.mark.parametrize(
    ("config", "connected"),
    [
        (cfg("10.0.0.5", "10.0.0.1"), False),  # disconnected
        (cfg(None, "10.0.0.1"), True),  # stale gateway, no address
        (cfg("10.0.0.5", None), True),  # no gateway (VPN, WSL switch)
        (cfg("169.254.3.4", "10.0.0.1"), True),  # no DHCP lease
        (cfg("not-an-ip", "10.0.0.1"), True),
    ],
)
def test_usable_paths_refuses(config, connected):
    assert winnet.usable_paths({"X": config}, {"X": (3, connected)}) == []


def test_usable_paths_excludes_tunnel_and_unknown_interfaces():
    configs = {"pathswitch": cfg("10.66.0.2", "10.66.0.1"), "Ghost": cfg("10.9.0.2", "10.9.0.1")}
    assert winnet.usable_paths(configs, {"pathswitch": (52, True)}, {"pathswitch"}) == []


def test_usable_paths_drops_second_adapter_on_same_network():
    configs = {
        "Ethernet": cfg("192.168.0.246", "192.168.0.1", "192.168.0.0/24", 25),
        "Wi-Fi": cfg("192.168.0.80", "192.168.0.1", "192.168.0.0/24", 55),
    }
    ifaces = {"Ethernet": (7, True), "Wi-Fi": (13, True)}
    assert [p.name for p in winnet.usable_paths(configs, ifaces)] == ["Ethernet"]


def test_usable_paths_keeps_different_networks_with_same_gateway_address():
    configs = {
        "Hotel": cfg("192.168.1.20", "192.168.1.1", "192.168.1.0/24", 25),
        "Travel router": cfg("192.168.1.20", "192.168.1.1", "192.168.1.0/25", 35),
    }
    ifaces = {"Hotel": (7, True), "Travel router": (8, True)}
    assert len(winnet.usable_paths(configs, ifaces)) == 2


def test_netsh_script_is_one_line_per_change_with_names_quoted():
    cmds = [
        winnet.add_route_cmd("192.0.2.0/24", "pathswitch"),
        winnet.delete_route_cmd("192.0.2.0/24", "Wi-Fi 2"),
    ]
    assert winnet.netsh_script(cmds).splitlines() == [
        "interface ipv4 add route 192.0.2.0/24 pathswitch metric=1 store=active",
        'interface ipv4 delete route 192.0.2.0/24 "Wi-Fi 2" store=active',
        "bye",
    ]


def test_netsh_errors_keeps_only_what_went_wrong():
    # Captured from netsh reading its standard input (2026-12-15).
    assert winnet.netsh_errors("netsh>Ok.\n\nnetsh>\n") == []
    denied = "netsh>The requested operation requires elevation (Run as administrator).\n\nnetsh>\n"
    assert winnet.netsh_errors(denied) == [
        "The requested operation requires elevation (Run as administrator)."
    ]


ROUTES = """
Publish  Type      Met  Prefix                    Idx  Gateway/Interface Name
-------  --------  ---  ------------------------  ---  ------------------------
No       Manual    0    0.0.0.0/0                   7  192.168.0.1
No       Manual    1    34.0.0.0/8                 52  pathswitch
No       Manual    1    203.0.113.7/32             13  10.182.250.225
"""


def test_parse_and_find_routes():
    routes = winnet.parse_netsh_routes(ROUTES)
    assert len(routes) == 3
    assert winnet.find_route(routes, "34.0.0.0/8") == winnet.Route("34.0.0.0/8", 52, "pathswitch")
    assert winnet.find_route(routes, "34.0.0.0/8", 7) is None
    assert winnet.find_route(routes, "203.0.113.7/32").target == "10.182.250.225"
    assert winnet.find_route(routes, "35.0.0.0/8") is None


def test_name_for_index():
    ifaces = winnet.parse_netsh_interfaces(INTERFACES)
    assert winnet.name_for_index(ifaces, 13) == "Wi-Fi"
    assert winnet.name_for_index(ifaces, 999) is None


def test_route_commands():
    assert winnet.add_route_cmd("1.2.3.4/32", "Wi-Fi", "10.0.0.1") == [
        "netsh",
        "interface",
        "ipv4",
        "add",
        "route",
        "1.2.3.4/32",
        "Wi-Fi",
        "10.0.0.1",
        "metric=1",
        "store=active",
    ]
    assert winnet.add_route_cmd("34.0.0.0/8", "pathswitch")[-3:] == [
        "pathswitch",
        "metric=1",
        "store=active",
    ]
    assert winnet.delete_route_cmd("1.2.3.4/32", "Wi-Fi", "10.0.0.1")[-2:] == [
        "10.0.0.1",
        "store=active",
    ]


def test_route_commands_reject_bad_input():
    with pytest.raises(ValueError):
        winnet.add_route_cmd("34.1.0.0/8", "x")
    with pytest.raises(ValueError):
        winnet.add_route_cmd("1.2.3.4/32", "x", "gateway")


def test_refuse_ipv6_cmd_routes_the_range_into_the_ipv4_only_tunnel():
    head = ["netsh", "interface", "ipv6"]
    route = ["route", "2001:db8::/32", "pathswitch"]
    assert winnet.refuse_ipv6_cmd("2001:db8::/32", "pathswitch", on=True) == [
        *head,
        "add",
        *route,
        "metric=1",
        "store=active",
    ]
    assert winnet.refuse_ipv6_cmd("2001:db8::/32", "pathswitch", on=False) == [
        *head,
        "delete",
        *route,
        "store=active",
    ]
    with pytest.raises(ValueError, match="not an IPv6 range"):
        winnet.refuse_ipv6_cmd("34.0.0.0/8", "pathswitch", on=True)


def test_wg_rebind_cmd_asks_for_a_fresh_random_port():
    assert winnet.wg_rebind_cmd("wg", "pathswitch") == [
        "wg",
        "set",
        "pathswitch",
        "listen-port",
        "0",
    ]


def test_wg_allowed_ips_cmd():
    assert winnet.wg_allowed_ips_cmd("wg", "pathswitch", "K=", ["10.66.0.0/24", "34.0.0.0/8"]) == [
        "wg",
        "set",
        "pathswitch",
        "peer",
        "K=",
        "allowed-ips",
        "10.66.0.0/24,34.0.0.0/8",
    ]
    with pytest.raises(ValueError):
        winnet.wg_allowed_ips_cmd("wg", "t", "K=", [])
