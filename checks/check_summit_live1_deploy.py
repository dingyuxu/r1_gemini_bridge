"""Offline tests of optional Live 1 deployment arguments. No Cloud SDK calls."""
import os
import unittest
from unittest.mock import patch

import deploy_summit


class Live1Deploy(unittest.TestCase):
    def settings(self, **env):
        with patch.dict(os.environ, env, clear=True):
            return deploy_summit.live1_settings()

    def test_default_preserves_service_settings_and_never_passes_plain_keys(self):
        self.assertEqual(self.settings(), ('', []))
        self.assertEqual(self.settings(GEMINI_API_KEY='example', SUMMIT_LIVE1_API_KEY='example'), ('', []))

    def test_explicit_location_or_pinned_reference(self):
        self.assertEqual(self.settings(SUMMIT_LIVE1_LOCATION=' us-central1 '),
                         (',SUMMIT_LIVE1_LOCATION=us-central1', []))
        self.assertEqual(self.settings(SUMMIT_LIVE1_SECRET='booth-live1:2'),
                         (',SUMMIT_LIVE1_LOCATION=', ['--update-secrets=SUMMIT_LIVE1_API_KEY=booth-live1:2']))

    def test_reject_conflicts_and_invalid_values_without_echoing_them(self):
        for env in [{'SUMMIT_LIVE1_LOCATION':'example,OTHER=x'},
                    {'SUMMIT_LIVE1_SECRET':'example'}, {'SUMMIT_LIVE1_SECRET':'example:latest'},
                    {'SUMMIT_LIVE1_SECRET':'example:1,BAD=example:2'},
                    {'SUMMIT_LIVE1_SECRET':'example:1', 'SUMMIT_LIVE1_LOCATION':'global'}]:
            with self.subTest(env=env), self.assertRaises(SystemExit) as error:
                self.settings(**env)
            self.assertNotIn('example', str(error.exception))
