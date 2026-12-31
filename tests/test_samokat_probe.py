import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from research import samokat_probe as probe


class SamokatProbeTests(unittest.TestCase):
    def run_probe(self, responses):
        output = io.StringIO()
        with patch.object(probe, "fetch", side_effect=responses) as fetch, redirect_stdout(output):
            probe.main()
        self.assertEqual([call.args[0] for call in fetch.call_args_list], list(probe.URLS))
        return output.getvalue()

    def test_discovery_ignores_foreign_challenge_url(self):
        def doc(obj):
            return 200, {}, json.dumps(obj).encode(), None

        output = self.run_probe([
            (401, {"WWW-Authenticate": 'Bearer resource_metadata="https://evil.example/secret"'},
             b"secret", None),
            doc({"resource": probe.MCP, "authorization_servers": [probe.ISSUER],
                 "scopes_supported": [probe.SCOPE], "secret": "secret"}),
            doc({"issuer": probe.ISSUER, "client_id_metadata_document_supported": True,
                 "code_challenge_methods_supported": ["S256"], "scopes_supported": [probe.SCOPE],
                 "secret": "secret"}),
        ])
        self.assertIn("Bearer challenge True PRM link matches False", output)
        self.assertIn("resource matches True showcase scope True", output)
        self.assertIn("client metadata document supported True", output)
        self.assertIn("PKCE S256 True", output)
        self.assertNotIn("secret", output)
        self.assertNotIn("evil.example", output)

    def test_failure_and_invalid_json_are_unknown(self):
        output = self.run_probe([
            (None, {}, b"", "gaierror errno=-3"),
            (200, {}, b"secret invalid JSON", None),
            (503, {}, b"secret", None),
        ])
        self.assertIn("invalid JSON", output)
        self.assertIn("resource matches unknown showcase scope unknown", output)
        self.assertIn("client metadata document supported unknown", output)
        self.assertIn("registration endpoint advertised unknown", output)
        self.assertNotIn("secret", output)

    def test_fetch_rejects_foreign_url(self):
        with patch.object(probe.OPENER, "open") as opener:
            self.assertIsNone(probe.fetch("https://example.org/mcp")[0])
            opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
