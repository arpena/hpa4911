"""Live test: hpa4911 client MAC discovery against the real AC on the LAN.

Read-only: only sends poll 228 (status request). No control commands.
Run on SL437: python3 test_mac_live.py <MAC>
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "custom_components", "hpa4911"))

# minimal stubs so the client module imports standalone
import importlib

client_mod = importlib.import_module("hpa4911_client")


async def main(mac_hex: str):
    client = client_mod.HPA4911AsyncClient()
    await client.connect()

    # poll_broadcast_once returns {MAC: IP}
    seen = await client.poll_broadcast_once(timeout=3.0)
    print("seen devices:", seen)

    mac_colon = ":".join(f"{b:02X}" for b in bytes.fromhex(mac_hex))
    if mac_colon in seen:
        print(f"PASS: {mac_colon} discovered at {seen[mac_colon]}")
    else:
        print(f"FAIL: {mac_colon} not discovered")
    client.close()


if __name__ == "__main__":
    mac = sys.argv[1] if len(sys.argv) > 1 else "accf2346fb40"
    asyncio.run(main(mac))
