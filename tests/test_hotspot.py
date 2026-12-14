from itertools import pairwise

import pytest

from pathswitch import hotspot
from pathswitch.config import parse_config
from pathswitch.hotspot import Rejoiner, Wlan

# The shape captured on the owner's PC (2026-12-14), Wi-Fi idle while the hotspot was on.
INTERFACES_IDLE = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wireless-AC 9462
    GUID                   : 00000000-0000-0000-0000-000000000000
    Physical address       : 00:00:00:00:00:00
    Interface type         : Primary
    State                  : disconnected
    Radio status           : Hardware On
                             Software On
"""

INTERFACES_TWO = """
There are 2 interfaces on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wireless-AC 9462
    State                  : connected
    SSID                   : Hotel Guest
    AP BSSID               : aa:bb:cc:dd:ee:ff
    Network type           : Infrastructure

    Name                   : Wi-Fi 2
    Description            : USB dongle
    State                  : disconnected
"""

NETWORKS = """
Interface name : Wi-Fi
There are 3 networks currently visible.

SSID 1 : Petit Bar \N{LATIN SMALL LETTER A WITH GRAVE} Vin_Guest
    Network type            : Infrastructure
    Authentication          : Open

SSID 2 : Sam's Phone
    Network type            : Infrastructure
    Authentication          : WPA2-Personal

SSID 3 :
    Network type            : Infrastructure

Interface name : Wi-Fi 2
There is 1 network currently visible.

SSID 1 : Spare Phone
    Network type            : Infrastructure
"""

PHONE = "Sam's Phone"  # an apostrophe, as real phone hotspot names have


def test_parse_interfaces_idle_adapter():
    assert hotspot.parse_interfaces(INTERFACES_IDLE) == {"Wi-Fi": Wlan("disconnected", None)}


def test_parse_interfaces_reads_each_adapter_and_ignores_bssid():
    assert hotspot.parse_interfaces(INTERFACES_TWO) == {
        "Wi-Fi": Wlan("connected", "Hotel Guest"),
        "Wi-Fi 2": Wlan("disconnected", None),
    }
    assert hotspot.parse_interfaces("") == {}
    assert hotspot.parse_interfaces("There is no wireless interface on the system.") == {}


def test_parse_networks_per_adapter_skips_hidden():
    assert hotspot.parse_networks(NETWORKS) == {
        "Wi-Fi": {"Petit Bar \N{LATIN SMALL LETTER A WITH GRAVE} Vin_Guest", PHONE},
        "Wi-Fi 2": {"Spare Phone"},
    }
    assert hotspot.parse_networks("SSID 1 : stray before any interface") == {}


def test_connect_cmd_names_profile_and_adapter():
    assert hotspot.connect_cmd("Wi-Fi", PHONE) == [
        "netsh",
        "wlan",
        "connect",
        f"name={PHONE}",
        "interface=Wi-Fi",
    ]


IDLE = {"Wi-Fi": Wlan("disconnected")}
IN_RANGE = {"Wi-Fi": {PHONE, "Other"}}


def rj(*names):
    return Rejoiner(names or (PHONE,), retry_s=60.0, max_retry_s=600.0)


def test_joins_a_listed_hotspot_in_range_when_wifi_idle():
    """The 2026-12-14 case: hotspot on, Wi-Fi idle beside Ethernet."""
    assert rj().choose(0.0, IDLE, IN_RANGE, True) == ("Wi-Fi", PHONE)


def test_hotspot_off_or_out_of_range_does_nothing():
    """Travelling, or the hotspot switched off: the normal case, nothing to do."""
    r = rj()
    assert r.choose(0.0, IDLE, {"Wi-Fi": {"Other"}}, True) is None
    assert r.choose(5.0, IDLE, {}, True) is None
    assert r.next_try == {} and r.fails == {}


def test_never_moves_wifi_off_another_network():
    r = rj()
    assert r.choose(0.0, {"Wi-Fi": Wlan("connected", "Hotel Guest")}, IN_RANGE, True) is None
    assert r.choose(0.0, {"Wi-Fi": Wlan("associating")}, IN_RANGE, True) is None


def test_nothing_when_not_allowed():
    """Switched off in the tray, or the backup budget spent (the watcher decides)."""
    assert rj().choose(0.0, IDLE, IN_RANGE, False) is None


def test_no_hotspots_listed_does_nothing():
    assert Rejoiner(()).choose(0.0, IDLE, IN_RANGE, True) is None


def test_failed_join_backs_off_doubling_to_a_ceiling():
    r = rj()
    tries = [t for t in range(0, 3000, 5) if r.choose(float(t), IDLE, IN_RANGE, True)]
    gaps = [b - a for a, b in pairwise(tries)]
    assert gaps[:5] == [60, 120, 240, 480, 600]
    assert set(gaps[4:]) == {600}


def test_backoff_resets_once_joined():
    r = rj()
    r.choose(0.0, IDLE, IN_RANGE, True)
    assert r.choose(10.0, IDLE, IN_RANGE, True) is None  # waiting out the retry
    r.choose(20.0, {"Wi-Fi": Wlan("connected", PHONE)}, {}, True)
    assert r.choose(30.0, IDLE, IN_RANGE, True) == ("Wi-Fi", PHONE)  # dropped again


def test_hotspot_back_in_range_is_tried_at_once():
    """Switched off then on again: no waiting out a backoff from before."""
    r = rj()
    r.choose(0.0, IDLE, IN_RANGE, True)
    r.choose(60.0, IDLE, IN_RANGE, True)  # second failure: next in 120 s
    assert r.choose(70.0, IDLE, {}, True) is None  # hotspot turned off
    assert r.choose(80.0, IDLE, IN_RANGE, True) == ("Wi-Fi", PHONE)


def test_owner_order_picks_between_hotspots_and_adapter_sees_its_own():
    r = rj("Spare Phone", PHONE)
    assert r.choose(0.0, IDLE, IN_RANGE, True) == ("Wi-Fi", PHONE)
    both = {"Wi-Fi": {PHONE, "Spare Phone"}}
    assert rj("Spare Phone", PHONE).choose(0.0, IDLE, both, True) == ("Wi-Fi", "Spare Phone")
    # a hotspot visible only to another adapter is not joined on this one
    assert rj().choose(0.0, IDLE, {"Wi-Fi 2": {PHONE}}, True) is None


def test_second_idle_adapter_is_used_when_the_first_is_busy():
    wlans = hotspot.parse_interfaces(INTERFACES_TWO)
    visible = hotspot.parse_networks(NETWORKS)
    assert rj("Spare Phone").choose(0.0, wlans, visible, True) == ("Wi-Fi 2", "Spare Phone")


GOOD = {"relay": "203.0.113.7", "peer_public_key": "K=", "games": {"Game.exe": ["198.51.100.0/24"]}}


def test_config_hotspots_default_and_custom():
    assert parse_config(dict(GOOD)).hotspots == ()
    assert parse_config({**GOOD, "hotspots": [PHONE]}).hotspots == (PHONE,)


@pytest.mark.parametrize("value", ["Phone", [""], [3], None])
def test_config_hotspots_rejects_bad_values(value):
    with pytest.raises(ValueError, match="hotspots must be a list of Wi-Fi profile names"):
        parse_config({**GOOD, "hotspots": value})
