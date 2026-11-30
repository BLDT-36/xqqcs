"""Tests for reading the Windows system proxy out of the registry.

The bug this guards against: `urllib` only honours HTTP_PROXY / HTTPS_PROXY
environment variables, and Windows keeps the proxy in the registry instead.
So on a machine where the browser reaches GitHub fine, the script went direct
and failed most of the time - it looked like a flaky network, and it was a
missing line of code.
"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import bounty_scout as bs


class TestWindowsProxy(unittest.TestCase):
    def _settings(self, enabled, server):
        """Patch winreg so QueryValueEx returns what we say."""
        fake = mock.MagicMock()
        values = {"ProxyEnable": enabled, "ProxyServer": server}

        def query(key, name):
            if name not in values:
                raise OSError("no such value")
            return values[name], 1

        fake.OpenKey.return_value = object()
        fake.QueryValueEx.side_effect = query
        fake.HKEY_CURRENT_USER = "HKCU"
        return mock.patch.dict(sys.modules, {"winreg": fake}), fake

    def test_host_port_form(self):
        patcher, _ = self._settings(1, "127.0.0.1:7890")
        with patcher, mock.patch.object(bs.os, "name", "nt"):
            self.assertEqual("http://127.0.0.1:7890", bs._windows_proxy())

    def test_disabled_proxy_is_ignored(self):
        patcher, _ = self._settings(0, "127.0.0.1:7890")
        with patcher, mock.patch.object(bs.os, "name", "nt"):
            self.assertEqual("", bs._windows_proxy())

    def test_per_protocol_form(self):
        patcher, _ = self._settings(1, "http=10.0.0.1:8080;https=10.0.0.2:8443")
        with patcher, mock.patch.object(bs.os, "name", "nt"):
            self.assertEqual("http://10.0.0.2:8443", bs._windows_proxy())

    def test_empty_server_is_ignored(self):
        patcher, _ = self._settings(1, "")
        with patcher, mock.patch.object(bs.os, "name", "nt"):
            self.assertEqual("", bs._windows_proxy())

    def test_missing_registry_key_is_not_an_error(self):
        fake = mock.MagicMock()
        fake.OpenKey.side_effect = OSError("no key")
        with mock.patch.dict(sys.modules, {"winreg": fake}), \
                mock.patch.object(bs.os, "name", "nt"):
            self.assertEqual("", bs._windows_proxy())

    def test_not_windows(self):
        with mock.patch.object(bs.os, "name", "posix"):
            self.assertEqual("", bs._windows_proxy())

    def test_env_var_wins_over_registry(self):
        patcher, _ = self._settings(1, "127.0.0.1:7890")
        env = {"HTTPS_PROXY": "http://env-proxy:3128"}
        with patcher, mock.patch.object(bs.os, "name", "nt"), \
                mock.patch.dict(os.environ, env, clear=False):
            opener = bs._proxy_opener()
            handlers = [h for h in opener.handlers
                        if isinstance(h, bs.urllib.request.ProxyHandler)]
            self.assertTrue(handlers)
            # the env proxy is what got configured, not the registry one
            self.assertIn("env-proxy:3128", str(handlers[0].proxies))


if __name__ == "__main__":
    unittest.main()
