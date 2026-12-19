import asyncio
import unittest

from devices.protocol import DeviceEvent
from gateway.hub import GatewayHub


class _Socket:
    def __init__(self):
        self.messages = []

    async def send_json(self, value):
        self.messages.append(value)


class GatewayHubTests(unittest.TestCase):
    def test_capability_event_is_replayed_to_later_desktop_connection(self):
        async def scenario():
            now = 1_700_000_000_000
            hub = GatewayHub(clock_ms=lambda: now)
            event = DeviceEvent.create(
                "android_hub_001",
                "device.capabilities.changed",
                {"capabilities": [{"name": "device.ping", "available": True}]},
                now_ms=now,
            )
            await hub.route_event(event)
            desktop = _Socket()

            self.assertTrue(await hub.register_desktop("android_hub_001", desktop))
            self.assertEqual("presence", desktop.messages[0]["kind"])
            self.assertEqual("event", desktop.messages[1]["kind"])
            self.assertEqual(event.to_dict(), desktop.messages[1]["message"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
