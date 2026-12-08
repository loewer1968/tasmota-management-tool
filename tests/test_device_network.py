import unittest

from tasmota_management_tool.data import device_network_details


class DeviceNetworkDetailsTests(unittest.TestCase):
    def test_extracts_both_interfaces_and_uses_chip_id_as_row_key(self):
        result = device_network_details({
            "StatusNET": {
                "Mac": "c4:de:e2:da:05:30",
                "IPAddress": "0.0.0.0",
                "Ethernet": {
                    "Mac": "c6:de:e2:da:05:31",
                    "IPAddress": "192.168.168.177",
                },
            },
        })

        self.assertEqual(result, {
            "esp_chip_id": "DA0530",
            "wlan_mac": "C4:DE:E2:DA:05:30",
            "ethernet_mac": "C6:DE:E2:DA:05:31",
            "wlan_ip": "—",
            "ethernet_ip": "192.168.168.177",
        })

    def test_missing_ethernet_interface_is_shown_as_unavailable(self):
        result = device_network_details({
            "StatusNET": {
                "Mac": "AA:BB:CC:11:22:33",
                "IPAddress": "192.168.1.10",
            },
        })

        self.assertEqual(result["esp_chip_id"], "112233")
        self.assertEqual(result["ethernet_mac"], "—")
        self.assertEqual(result["ethernet_ip"], "—")

    def test_requires_valid_wlan_mac_for_chip_id(self):
        with self.assertRaisesRegex(ValueError, "MAC-Adressformat"):
            device_network_details({"StatusNET": {"Mac": "not-a-mac"}})


if __name__ == "__main__":
    unittest.main()
