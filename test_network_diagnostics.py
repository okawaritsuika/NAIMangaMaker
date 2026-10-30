import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.response import addinfourl

import network_diagnostics


class NetworkDiagnostics(unittest.TestCase):
    def test_offline_exercises_real_https_setup_without_external_connections(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'result.json'
            self.assertEqual(network_diagnostics.run(output), 0)
            result = json.loads(output.read_text(encoding='utf-8'))
        self.assertTrue(result['success'])
        self.assertTrue(all(result['tls'].values()))
        self.assertTrue(all(result['probes'].values()))
        self.assertEqual(result['offline_transport_requests'], 6)
        self.assertEqual(result['network_connect_calls'], 0)
        self.assertEqual(result['dns_calls'], 0)

    def test_missing_ssl_dependency_fails_before_mocked_requests(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'result.json'
            with patch('ssl.create_default_context', side_effect=FileNotFoundError(2, 'missing policy')):
                self.assertEqual(network_diagnostics.run(output), 1)
            result = json.loads(output.read_text(encoding='utf-8'))
        self.assertFalse(result['success'])
        self.assertEqual(result['error']['type'], 'FileNotFoundError')

    def test_online_uses_only_unauthenticated_gets(self):
        requests = []

        def respond(request, timeout):
            requests.append(request)
            if len(requests) < 3:
                raise HTTPError(request.full_url, 401 if len(requests) == 1 else 405,
                                'Expected unauthenticated status', {}, io.BytesIO())
            return addinfourl(io.BytesIO(b'{}'), {}, request.full_url, 200)

        with patch('urllib.request.urlopen', side_effect=respond):
            result = network_diagnostics.online_checks()
        self.assertEqual(len(requests), 3)
        for request in requests:
            self.assertEqual(request.get_method(), 'GET')
            self.assertIsNone(request.data)
            self.assertFalse(request.has_header('Authorization'))
        self.assertEqual([row['http_status'] for row in result.values()], [401, 405, 200])

    def test_online_does_not_hide_tls_failure(self):
        with patch('urllib.request.urlopen', side_effect=OSError('TLS failed')):
            with self.assertRaises(OSError):
                network_diagnostics.online_checks()


if __name__ == '__main__':
    unittest.main()
