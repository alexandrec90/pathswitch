import pytest

from pathswitch import ipv6switch
from pathswitch.config import parse_config
from pathswitch.ipv6switch import Ipv6Switch

IPV6_INTERFACES = """
Idx     Met         MTU          State                Name
---  ----------  ----------  ------------  ---------------------------
  1          75  4294967295  connected     Loopback Pseudo-Interface 1
  6          25        1440  connected     Ethernet
 12          25        1500  disconnected  Local Area Connection* 2
"""


def test_parse_bound_lists_adapters_with_ipv6():
    assert ipv6switch.parse_bound(IPV6_INTERFACES) == {
        "Loopback Pseudo-Interface 1",
        "Ethernet",
        "Local Area Connection* 2",
    }
    assert ipv6switch.parse_bound("") == set()


def test_binding_cmd_enables_and_disables_and_quotes():
    on = ipv6switch.binding_cmd("Wi-Fi", True)
    assert on[-1] == "Enable-NetAdapterBinding -Name 'Wi-Fi' -ComponentID ms_tcpip6"
    off = ipv6switch.binding_cmd("Bob's Wi-Fi", False)
    assert off[-1] == "Disable-NetAdapterBinding -Name 'Bob''s Wi-Fi' -ComponentID ms_tcpip6"


def sw():
    return Ipv6Switch(("Wi-Fi",), grace_s=20.0)


def test_off_on_a_network_with_ipv4():
    """The hotspot case (2026-12-13): IPv4 gateway present, IPv6 bound -> unbind."""
    assert sw().changes(0.0, {"Wi-Fi"}, {"Wi-Fi": True}, {"Wi-Fi"}, True) == [("Wi-Fi", False)]


def test_already_off_needs_no_change():
    assert sw().changes(0.0, set(), {"Wi-Fi": True}, {"Wi-Fi"}, True) == []


def test_on_after_grace_on_an_ipv6_only_network():
    s = sw()
    assert s.changes(0.0, set(), {"Wi-Fi": True}, set(), True) == []
    assert s.changes(19.0, set(), {"Wi-Fi": True}, set(), True) == []
    assert s.changes(20.0, set(), {"Wi-Fi": True}, set(), True) == [("Wi-Fi", True)]
    # once on, it stays on while the network still has no IPv4
    assert s.changes(25.0, {"Wi-Fi"}, {"Wi-Fi": True}, set(), True) == []


def test_off_again_when_the_network_gains_ipv4():
    s = sw()
    s.changes(0.0, set(), {"Wi-Fi": True}, set(), True)
    s.changes(30.0, set(), {"Wi-Fi": True}, set(), True)
    assert s.changes(35.0, {"Wi-Fi"}, {"Wi-Fi": True}, {"Wi-Fi"}, True) == [("Wi-Fi", False)]


def test_a_gateway_restarts_the_grace_period():
    s = sw()
    s.changes(0.0, set(), {"Wi-Fi": True}, set(), True)
    s.changes(10.0, set(), {"Wi-Fi": True}, {"Wi-Fi"}, True)
    assert s.changes(25.0, set(), {"Wi-Fi": True}, set(), True) == []
    assert s.changes(45.0, set(), {"Wi-Fi": True}, set(), True) == [("Wi-Fi", True)]


def test_disconnected_leaves_it_alone():
    assert sw().changes(100.0, set(), {"Wi-Fi": False}, set(), True) == []
    assert sw().changes(100.0, {"Wi-Fi"}, {"Wi-Fi": False}, set(), True) == []


def test_switched_off_restores_windows_default():
    assert sw().changes(0.0, set(), {"Wi-Fi": True}, {"Wi-Fi"}, False) == [("Wi-Fi", True)]
    assert sw().changes(0.0, set(), {"Wi-Fi": False}, set(), False) == [("Wi-Fi", True)]
    assert sw().changes(0.0, {"Wi-Fi"}, {"Wi-Fi": True}, {"Wi-Fi"}, False) == []


def test_unmanaged_and_absent_adapters_are_never_touched():
    s = Ipv6Switch(("Wi-Fi 2",))
    assert s.changes(0.0, {"Ethernet"}, {"Ethernet": True}, {"Ethernet"}, True) == []


GOOD = {"relay": "203.0.113.7", "peer_public_key": "K=", "games": {"G.exe": ["198.51.100.0/24"]}}


def test_config_ipv6_managed_default_and_custom():
    assert parse_config(dict(GOOD)).ipv6_managed == ("Wi-Fi",)
    assert parse_config({**GOOD, "ipv6_managed": []}).ipv6_managed == ()
    assert parse_config({**GOOD, "ipv6_managed": ["WLAN"]}).ipv6_managed == ("WLAN",)


@pytest.mark.parametrize("value", ["Wi-Fi", [""], [3], None])
def test_config_ipv6_managed_rejects_bad_values(value):
    with pytest.raises(ValueError, match="ipv6_managed"):
        parse_config({**GOOD, "ipv6_managed": value})
