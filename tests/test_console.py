import io
import queue
import threading
import tkinter as tk
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tasmota_management_tool.app import ConsoleLogView, ManagementToolApp


class ConsoleLogViewTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.view = ConsoleLogView(self.root)

    def tearDown(self):
        self.root.destroy()

    def test_filter_preserves_live_fragments_and_can_be_removed(self):
        self.view.append("first\nERR")
        self.view.query.set("error")
        self.view.filter.set(True)
        self.view.append("OR happened\nother\nerror again")
        text = self.view.text
        self.assertEqual(text.get("1.0", "end-1c"), "first\nERROR happened\nother\nerror again")
        self.assertTrue(text.tag_nextrange("search_hidden", "1.0", "2.0"))
        self.assertFalse(text.tag_nextrange("search_hidden", "2.0", "3.0"))
        self.assertTrue(text.tag_nextrange("search_hidden", "3.0", "4.0"))
        self.assertEqual(str(text.tag_nextrange("search_match", "2.0", "3.0")[0]), "2.0")
        self.view.filter.set(False)
        self.assertEqual(text.tag_ranges("search_hidden"), ())
        self.view.query.set("")
        self.assertEqual(text.tag_ranges("search_match"), ())
        self.assertEqual(text.get("1.0", "end-1c"), "first\nERROR happened\nother\nerror again")

    def test_regex_errors_zero_width_and_independent_marking(self):
        self.view.append("abc 12\nxyz\n")
        self.view.query.set(r"\d+")
        self.view.regex.set(True)
        self.view.filter.set(True)
        self.assertEqual(str(self.view.text.tag_nextrange("search_match", "1.0")[0]), "1.4")
        self.view.mark.set(False)
        self.assertEqual(self.view.text.tag_ranges("search_match"), ())
        self.assertTrue(self.view.text.tag_ranges("search_hidden"))
        self.view.query.set("[")
        self.assertIn("Ungültiger", self.view.search_status.get())
        self.assertEqual(self.view.text.tag_ranges("search_hidden"), ())
        self.view.mark.set(True)
        self.view.query.set("^")
        self.assertEqual(self.view.search_status.get(), "")
        self.assertEqual(self.view.text.tag_ranges("search_match"), ())
        self.assertEqual(self.view.text.tag_ranges("search_hidden"), ())

    def test_autoscroll_is_optional(self):
        with patch.object(self.view.text, "see", wraps=self.view.text.see) as see:
            self.view.autoscroll.set(False)
            self.view.append("new entry\n")
            self.view.query.set("entry")
            see.assert_not_called()
            self.view.autoscroll.set(True)
            self.view._scroll_if_enabled()
            see.assert_called_once_with("end")

    def test_highlight_after_non_bmp_character(self):
        self.view.append("🌡 ERROR\n")
        self.view.query.set("ERROR")
        start, end = self.view.text.tag_nextrange("search_match", "1.0")
        self.assertEqual(self.view.text.get(start, end), "ERROR")


class StopAfterWait:
    def __init__(self, stop_on_wait):
        self.stopped = False
        self.waits = []
        self.stop_on_wait = stop_on_wait

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.waits.append(delay)
        if len(self.waits) == self.stop_on_wait:
            self.stopped = True
        return self.stopped


class ConsoleReconnectTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(console_queue=queue.Queue(),
                                   _network_console_url=ManagementToolApp._network_console_url)
        self.connection = ("example.test", 80, "admin", "")

    def events(self):
        result = []
        while not self.app.console_queue.empty():
            result.append(self.app.console_queue.get_nowait())
        return result

    def test_timeout_recovers_without_resetting_log_cursor(self):
        stop = StopAfterWait(3)
        responses = [io.BytesIO(b"42}1unused}1first"), TimeoutError("timeout"),
                     io.BytesIO(b"43}1unused}1second")]
        with patch("urllib.request.urlopen", side_effect=responses) as urlopen:
            ManagementToolApp._poll_tcp_console(self.app, stop, self.connection)
        self.assertEqual(stop.waits, [1.5, 1, 1.5])
        self.assertIn("c2=42", urlopen.call_args_list[1].args[0].full_url)
        self.assertIn("c2=42", urlopen.call_args_list[2].args[0].full_url)
        messages = [payload for _, kind, payload in self.events() if kind == "data"]
        self.assertTrue(any("unterbrochen" in message for message in messages))
        self.assertTrue(any("wiederhergestellt" in message for message in messages))
        self.assertTrue(any("second" in message for message in messages))

    def test_retries_back_off_and_disconnect_interrupts_wait(self):
        stop = StopAfterWait(5)
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timeout")) as urlopen:
            ManagementToolApp._poll_tcp_console(self.app, stop, self.connection)
        self.assertEqual(stop.waits, [1, 2, 4, 8, 15])
        self.assertEqual(urlopen.call_count, 5)
        self.assertEqual(self.events()[-1][1], "closed")

    def test_http_error_is_not_retried(self):
        stop = StopAfterWait(1)
        error = urllib.error.HTTPError("http://example.test", 401, "Unauthorized", {}, None)
        with patch("urllib.request.urlopen", side_effect=error) as urlopen:
            ManagementToolApp._poll_tcp_console(self.app, stop, self.connection)
        urlopen.assert_called_once()
        self.assertEqual(stop.waits, [])
        self.assertEqual(self.events()[0][1], "error")

    def test_disconnect_interrupts_real_retry_wait(self):
        stop = threading.Event()
        attempted = threading.Event()

        def timeout(*_args, **_kwargs):
            attempted.set()
            raise TimeoutError("timeout")

        with patch("urllib.request.urlopen", side_effect=timeout) as urlopen:
            worker = threading.Thread(target=ManagementToolApp._poll_tcp_console,
                                      args=(self.app, stop, self.connection))
            worker.start()
            self.assertTrue(attempted.wait(2))
            stop.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        urlopen.assert_called_once()

    def test_command_timeout_is_reported_without_resending(self):
        stop = threading.Event()
        with patch("urllib.request.urlopen", side_effect=TimeoutError("timeout")) as urlopen:
            ManagementToolApp._send_tcp_console_command(self.app, "Restart 1", stop, self.connection)
        urlopen.assert_called_once()
        _, kind, message = self.events()[0]
        self.assertEqual(kind, "data")
        self.assertIn("Befehl fehlgeschlagen", message)

    def test_old_session_events_do_not_disconnect_new_session(self):
        old, current = threading.Event(), threading.Event()
        app = SimpleNamespace(console_queue=queue.Queue(), console_stop=current,
                              _append_console=Mock(), disconnect_console=Mock(), after=Mock(),
                              _drain_console_queue=Mock())
        app.console_queue.put((old, "error", "old error"))
        app.console_queue.put((old, "closed", None))
        app.console_queue.put((current, "data", "current"))
        ManagementToolApp._drain_console_queue(app)
        app.disconnect_console.assert_not_called()
        app._append_console.assert_called_once_with("current")


if __name__ == "__main__":
    unittest.main()
