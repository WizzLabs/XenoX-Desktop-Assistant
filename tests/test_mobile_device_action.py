import json
import unittest

from actions.mobile_device import mobile_device
from devices.bootstrap import reset_for_tests


class MobileDeviceActionTests(unittest.TestCase):
    def setUp(self):
        reset_for_tests()

    def tearDown(self):
        reset_for_tests()

    def test_action_routes_ping_through_manager_and_mock_transport(self):
        result = json.loads(mobile_device({"operation": "device.ping"}))

        self.assertTrue(result["success"])
        self.assertTrue(result["data"]["pong"])
        self.assertEqual("android_mock_001", result["data"]["deviceId"])

    def test_action_does_not_claim_unimplemented_mobile_capabilities(self):
        result = json.loads(mobile_device({"operation": "device.battery"}))

        self.assertFalse(result["success"])
        self.assertEqual("unsupported_operation", result["error"]["code"])


if __name__ == "__main__":
    unittest.main()
