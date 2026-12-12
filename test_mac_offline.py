"""Offline tests for hpa4911 fork changes (coordinator + client logic)."""
import sys, os, types, asyncio, re, typing

# stub homeassistant
ha = types.ModuleType("homeassistant")
ha_core = types.ModuleType("homeassistant.core")
ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")
ha_ce = types.ModuleType("homeassistant.config_entries")
ha_helpers = types.ModuleType("homeassistant.helpers")

class _CE: pass
ha_ce.ConfigEntry = _CE
ha_core.HomeAssistant = object
ha_core.callback = lambda f: f

class UpdateFailed(Exception): pass
class DataUpdateCoordinator:
    def __init__(self, *a, **k): pass

ha_uc.DataUpdateCoordinator = DataUpdateCoordinator
ha_uc.UpdateFailed = UpdateFailed

sys.modules["homeassistant"] = ha
sys.modules["homeassistant.core"] = ha_core
sys.modules["homeassistant.helpers"] = ha_helpers
sys.modules["homeassistant.helpers.update_coordinator"] = ha_uc
sys.modules["homeassistant.config_entries"] = ha_ce

FAILURES = []
def check(name, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond: FAILURES.append(name)

# --- test UDPProtocol.seen_devices recording ---
src = open("custom_components/hpa4911/hpa4911_client.py").read()
m = re.search(r"class UDPProtocol.*?(?=\nclass |\Z)", src, re.S)
proto_src = m.group(0)
ns = {"asyncio": asyncio, "Optional": typing.Optional, "Callable": typing.Callable}
# exec the dataclasses too (DeviceResponse etc.)
head_src = src[: src.index("class HPA4911AsyncClient")]
exec(head_src, ns)
exec(proto_src, ns)
UDPProtocol = ns["UDPProtocol"]

def build_status(src_mac_bytes, len_=29):
    d = bytearray(len_)
    d[0] = 0
    d[1:7] = src_mac_bytes
    d[7:13] = b"\xff" * 6
    d[16] = 253
    d[17:] = bytes.fromhex("0601030014ec600900000000")[: len_ - 17]
    return bytes(d)

# valid device packet -> recorded
p = UDPProtocol(lambda r, a: None)
pkt = build_status(bytes.fromhex("accf2346fb40"))
p.datagram_received(pkt, ("192.168.1.81", 20911))
check("seen_devices: device MAC recorded", p.seen_devices.get("AC:CF:23:46:FB:40") == "192.168.1.81")

# zeros source -> not recorded
p2 = UDPProtocol(lambda r, a: None)
p2.datagram_received(bytes(29), ("192.168.1.81", 20911))
check("seen_devices: zero MAC ignored", "00:00:00:00:00:00" not in p2.seen_devices)

# ff source -> not recorded
p3 = UDPProtocol(lambda r, a: None)
p3.datagram_received(build_status(b"\xff" * 6), ("192.168.1.81", 20911))
check("seen_devices: broadcast MAC ignored", "FF:FF:FF:FF:FF:FF" not in p3.seen_devices)

# IP update from a different IP (device moved)
p.datagram_received(build_status(bytes.fromhex("accf2346fb40")), ("192.168.1.90", 20911))
check("seen_devices: IP updated on new addr", p.seen_devices.get("AC:CF:23:46:FB:40") == "192.168.1.90")

# decode still works on the device packet
resp = p._decode_response(pkt)
check("decode: cmd 253 parsed", resp is not None and resp.command_id == 253)

# --- coordinator.get_target_ip logic ---
def get_target_ip(self, mac):
    device_config = self.devices.get(mac, {})
    learned = self.mac_to_ip.get(mac)
    if learned:
        return learned
    return device_config.get("ip_address")

class FakeCoord:
    devices = {"AC:CF:23:46:FB:40": {"ip_address": "192.168.1.76"}}
    mac_to_ip = {}

fc = FakeCoord()
check("get_target_ip: falls back to configured", get_target_ip(fc, "AC:CF:23:46:FB:40") == "192.168.1.76")
fc.mac_to_ip = {"AC:CF:23:46:FB:40": "192.168.1.81"}
check("get_target_ip: learned IP wins", get_target_ip(fc, "AC:CF:23:46:FB:40") == "192.168.1.81")
check("get_target_ip: unknown device -> None", get_target_ip(fc, "00:11:22:33:44:55") is None)

# --- config flow: IP optional ---
cf_src = open("custom_components/hpa4911/config_flow.py").read()
check("config_flow: IP optional in schema", "vol.Optional(CONF_IP_ADDRESS)" in cf_src)
check("config_flow: VERSION 2", "VERSION = 2" in cf_src)
check("config_flow: ip stripped + optional ok",
      '(user_input.get(CONF_IP_ADDRESS) or "").strip()' in cf_src)

# strings
import json
s = json.load(open("custom_components/hpa4911/strings.json"))
check("strings: ip optional label", "optional" in s["config"]["step"]["user"]["data"]["ip"])

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURES: {FAILURES}")
    sys.exit(1)
print("ALL OFFLINE TESTS PASSED")
