"""Summit audio selection and offline PCM handoff."""
import os
import unittest
from unittest.mock import patch

from robot_view.summit import live


class AudioConfig(unittest.TestCase):
    def test_native_voice_and_optional_override(self):
        for voice, expected in [('', 'Sulafat'), ('  ', 'Sulafat'), ('Aoede', 'Aoede')]:
            with self.subTest(voice=voice), patch.dict(os.environ, {'VOICE':voice}, clear=True):
                config = live._config()
                self.assertEqual(config.response_modalities, ['AUDIO'])
                self.assertEqual(config.speech_config.voice_config.prebuilt_voice_config.voice_name, expected)
                self.assertIsNotNone(config.output_audio_transcription)
                self.assertIn('普通话', config.system_instruction.parts[0].text)

    def test_text_model_does_not_request_a_voice(self):
        config = live._config(text_only=True)
        self.assertEqual(config.response_modalities, ['TEXT'])
        self.assertIsNone(config.speech_config)
        self.assertIsNone(config.output_audio_transcription)
