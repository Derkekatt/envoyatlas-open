import json
from types import SimpleNamespace
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase

from .engine_runtime import initialize_position


class EnginePermissionTests(SimpleTestCase):
    def test_permission_denied_cached_binary_is_rebuilt_for_current_user_once(self):
        position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {}}
        completed = SimpleNamespace(returncode=0, stdout=json.dumps(position), stderr="")
        with patch.dict("os.environ", {}, clear=True), patch("home.engine_runtime.bridge_executable", side_effect=["old.exe", "own.exe"]) as executable, patch("home.engine_runtime.subprocess.run", side_effect=[PermissionError("Access denied"), completed]) as runner:
            self.assertEqual(initialize_position({}, {}), position)
            self.assertEqual(executable.call_args_list[-1].kwargs, {"fresh_permissions": True})
            self.assertEqual(runner.call_count, 2)
            request = json.loads(runner.call_args.kwargs["input"])
            self.assertEqual(request["operation"], "initialize")

    def test_configured_binary_is_not_silently_replaced_when_access_is_denied(self):
        with patch.dict("os.environ", {"GODIP_BRIDGE_PATH": "configured.exe"}), patch("home.engine_runtime.bridge_executable", return_value="configured.exe"), patch("home.engine_runtime.subprocess.run", side_effect=PermissionError("Access denied")) as runner:
            with self.assertRaisesMessage(ValueError, "tilgangsrettigheter"):
                initialize_position({}, {})
            self.assertEqual(runner.call_count, 1)
