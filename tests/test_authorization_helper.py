import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from automation.authorize_google_web import AuthorizationServer


class AuthorizationHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.output = Path(self.temp.name) / 'credentials.json'
        self.server = AuthorizationServer(('127.0.0.1', 0), self.output)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_cross_origin_client_upload_is_rejected(self):
        request = urllib.request.Request(self.origin + '/client', data=b'{}', method='POST', headers={'Origin': 'https://unrelated.example'})
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(request)
        self.assertEqual(result.exception.code, 403)
        self.assertFalse(self.output.exists())

    def test_client_secret_is_never_returned_to_browser(self):
        client = {'installed': {'client_id': 'test.apps.googleusercontent.com', 'client_secret': 'SYNTHETIC_SECRET_CANARY'}}
        request = urllib.request.Request(self.origin + '/client', data=json.dumps(client).encode(), method='POST', headers={'Origin': self.origin, 'X-CSRF-Token': self.server.csrf})
        response = urllib.request.urlopen(request).read().decode()
        self.assertIn('accounts.google.com', response)
        self.assertNotIn('SYNTHETIC_SECRET_CANARY', response)
        self.assertFalse(self.output.exists())

    def test_callback_without_valid_state_never_stores_credentials(self):
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(self.origin + '/callback?state=invalid&code=invalid')
        self.assertEqual(result.exception.code, 400)
        self.assertFalse(self.output.exists())


if __name__ == '__main__': unittest.main()
