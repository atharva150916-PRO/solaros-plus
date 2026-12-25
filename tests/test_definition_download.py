"""Use tiny local fixture children and pipes; never download real definitions."""
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from originos import usb_backend as usb


class DefinitionDownloadTests(unittest.TestCase):
    def inactive(self, command, **kwargs):
        self.assertEqual(command, ['/usr/bin/systemctl', 'is-active', '--quiet', 'clamav-freshclam.service'])
        return SimpleNamespace(returncode=3)

    def fixture(self, code):
        self.processes = []
        def popen(command, **kwargs):
            self.assertEqual(command, ['/usr/bin/freshclam', '--stdout', '--show-progress'])
            self.assertTrue(kwargs['start_new_session'])
            process = subprocess.Popen([sys.executable, '-u', '-c', code], **kwargs)
            self.processes.append(process)
            self.addCleanup(lambda: usb._stop_definition_child(process))
            return process
        return popen

    def test_live_freshclam_messages_are_streamed_and_success_requires_valid_definitions(self):
        messages = []
        popen = self.fixture("import time; print('daily.cvd: 40%',flush=True);time.sleep(.05);print('daily.cvd: 100%',flush=True)")
        with patch.object(usb, 'definitions_ready', return_value=True):
            result = usb.refresh_definitions(self.inactive, progress=messages.append, popen=popen, timeout=2)
        self.assertTrue(result['ok'])
        self.assertIn('daily.cvd: 40%', messages)
        self.assertIn('daily.cvd: 100%', messages)
        self.assertIsNotNone(self.processes[0].poll())

    def test_cancel_stops_only_this_download_and_does_not_kill_an_unrelated_process(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader); self.addCleanup(os.close, writer)
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(20)'], start_new_session=True)
        self.addCleanup(lambda: usb._stop_definition_child(unrelated))
        popen = self.fixture("import time;print('fixture download started',flush=True);time.sleep(20)")
        messages = []
        def progress(message):
            messages.append(message)
            if message == 'fixture download started':
                os.write(writer, b'{"action":"cancel"}\n')
        result = usb.refresh_definitions(self.inactive, progress=progress, control=usb.DefinitionControl(reader), popen=popen, timeout=3)
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['ok'])
        self.assertIsNotNone(self.processes[0].poll())
        self.assertIsNone(unrelated.poll())

    def test_streaming_client_disconnection_cancels_without_starting_a_child(self):
        reader, writer = os.pipe(); os.close(writer)
        self.addCleanup(os.close, reader)
        result = usb.refresh_definitions(self.inactive, control=usb.DefinitionControl(reader),
                                        popen=lambda *a, **k: self.fail('Cancelled child was started'))
        self.assertTrue(result['cancelled'])

    def test_timeout_terminates_the_owned_child(self):
        popen = self.fixture('import time;time.sleep(20)')
        with self.assertRaisesRegex(usb.UsbError, 'timed out'):
            usb.refresh_definitions(self.inactive, popen=popen, timeout=.02)
        self.assertIsNotNone(self.processes[0].poll())

    def test_request_reader_does_not_consume_the_later_cancel_message(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader); self.addCleanup(os.close, writer)
        os.write(writer, b'{"action":"refresh-definitions","stream":true}\n{"action":"cancel"}\n')
        request = usb._read_request(reader)
        self.assertIs(request['stream'], True)
        self.assertTrue(usb.DefinitionControl(reader).poll())

    def test_messages_strip_terminal_controls_and_proxy_credentials(self):
        message = usb._definition_message(b'\x1b[31mERROR https://name:secret@example.invalid/main\x00\n')
        self.assertNotIn('secret', message)
        self.assertNotIn('\x1b', message)
        self.assertNotIn('\x00', message)
