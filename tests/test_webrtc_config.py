import os
import unittest
from unittest.mock import patch

from backend.config import _load_ice_servers


class WebRTCConfigTests(unittest.TestCase):
    def test_default_uses_stun_for_vm_and_nat_peers(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                _load_ice_servers(),
                [{"urls": "stun:stun.cloudflare.com:3478"}],
            )

    def test_environment_can_supply_turn_credentials(self):
        value = '[{"urls":"turn:turn.example.com:3478","username":"agent","credential":"secret"}]'
        with patch.dict(os.environ, {"WEBRTC_ICE_SERVERS": value}):
            self.assertEqual(
                _load_ice_servers(),
                [{
                    "urls": "turn:turn.example.com:3478",
                    "username": "agent",
                    "credential": "secret",
                }],
            )


if __name__ == "__main__":
    unittest.main()