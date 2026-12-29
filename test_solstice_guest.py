import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import solstice_guest as guest


def sba(row, col):
    return bytes([0x11, row, col])


def eb(text):
    return text.encode("cp037")


def menu(title="AS/400 Main Menu", prompt="Selection or command", field=b"", read=True,
         ffw=0x5000, attr=0x24, cursor=(20, 7)):
    # Synthetic full repaint in the same grammar as Solstice build_image.
    return (b"\x04\x40\x04\x11\x00\x18"
            + sba(1, 1) + b"\x27" + eb("MAIN") + b"\x20"
            + sba(1, 29) + b"\x22" + eb(title)
            + sba(19, 1) + b"\x20" + eb(prompt)
            + sba(20, 1) + b"\x20" + eb("===>")
            + sba(20, 6) + b"\x1d" + ffw.to_bytes(2, "big")
            + bytes([attr, 0, 153]) + field.ljust(153, b"\0")
            + bytes([0x13, *cursor]) + (guest.READS[0] if read else b""))


class ScreenTests(unittest.TestCase):
    def test_menu_recognition_and_address(self):
        screen = guest.decode_repaint(menu())
        field = screen.command_field()
        self.assertEqual((field.start // 80 + 1, field.start % 80 + 1, field.length), (20, 7, 153))
        self.assertIn("AS/400 Main Menu", screen.lines()[0])
        self.assertIn("===>", screen.lines()[19])

    def test_fail_closed(self):
        for ds in (
            menu(title="Sign On"), menu(title="Display Job"),
            menu(prompt="Enter option"), menu(field=eb("WRKACTJOB")),
            menu(read=False), menu(ffw=0x6800), menu(attr=0x27),
            menu(cursor=(20, 8)), menu()[:-4] + b"\x04\x72",
            menu()[:-7] + b"\x10\x00\x01\x00" + menu()[-7:],
            menu()[:10], b"\x04\x11\x00\x00",
        ):
            with self.subTest(ds=ds[:20]), self.assertRaises(guest.Refused):
                guest.decode_repaint(ds).command_field()

    def test_hidden_input_never_rendered(self):
        screen = guest.decode_repaint(menu(title="Sign On", attr=0x27, field=eb("SECRET")))
        self.assertNotIn("SECRET", "\n".join(screen.lines()))

    def test_repaint_repeat_and_alternate_space(self):
        screen = guest.decode_repaint(b"\x04\x20\x00\x04\x11\x00\x00"
                                      + sba(1, 129) + bytes([2, 1, 132]) + eb("A")
                                      + bytes([0x13, 1, 1]))
        self.assertEqual((screen.rows, screen.cols), (27, 132))
        self.assertTrue(screen.lines()[0].endswith("AAAA"))

    def test_wire_record_and_read_only_negotiation(self):
        left, right = socket.socketpair()
        with left, right:
            wire = guest.wrap_record(menu())
            negotiation = bytes([255, 253, 0, 255, 251, 0, 255, 253, 25,
                                 255, 251, 25, 255, 253, 24, 255, 250, 24, 1, 255, 240])
            def server():
                right.sendall(negotiation[:7])
                right.sendall(negotiation[7:] + wire[:23])
                right.sendall(wire[23:])
            t = threading.Thread(target=server)
            t.start()
            link = guest.Telnet(left, "IBM-3179-2")
            screen = link.receive()
            t.join()
            right.settimeout(1)
            replies = b""
            expected = bytes([255, 250, 24, 0]) + b"IBM-3179-2" + bytes([255, 240])
            while expected not in replies:
                replies += right.recv(4096)
            self.assertNotIn(b"\xff\xef", replies)
            link.send_shutdown(screen)
            record = b""
            while not record.endswith(b"\xff\xef"):
                record += right.recv(4096)
            inbound = guest.unpack_record(record[:-2].replace(b"\xff\xff", b"\xff"))
            self.assertEqual(inbound[:6], bytes([20, 7, 0xf1, 0x11, 20, 7]))
            self.assertEqual(inbound[6:].decode("cp037"), "PWRDWNSYS OPTION(*IMMED) RESTART(*NO)")

    def test_invalid_record_header(self):
        with self.assertRaises(guest.Refused):
            guest.unpack_record(b"\x00\xff\x12\xa0\x00\x00\x04\x00\x00\x03")


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vm = Path(temp.name)
        session = self.vm / "sessions/run"
        session.mkdir(parents=True)
        (session.parent / "current").symlink_to(session)
        self.log = session / "operator.log"
        self.log.write_text("Old log\n")
        self.target = guest.Target(self.vm, session, "127.0.0.1", 12345, 2325, "IBM-3179-2")
        self.screen = guest.decode_repaint(menu())
        self.preview = guest.Preview(self.target, self.screen, 0)

    def test_other_clients_can_remain_connected(self):
        link = MagicMock()
        link.receive.return_value = self.screen
        preview = guest.Preview(self.target, self.screen, 2)
        with patch.object(guest, "running_console", side_effect=[("127.0.0.1", 2), ("127.0.0.1", 3)]), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            guest.shutdown(preview, timeout=0)
        link.send_shutdown.assert_called_once_with(self.screen)

    def test_changed_endpoint_refuses_input_even_with_other_clients(self):
        link = MagicMock()
        link.receive.return_value = self.screen
        with patch.object(guest, "running_console", side_effect=[("127.0.0.1", 2), ("::1", 3)]), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            with self.assertRaisesRegex(guest.Refused, "endpoint changed"):
                guest.shutdown(self.preview, timeout=0)
        link.send_shutdown.assert_not_called()

    def test_changed_screen_refused_without_input(self):
        link = MagicMock()
        link.receive.return_value = guest.decode_repaint(menu(field=eb("WRKACTJOB")))
        with patch.object(guest, "running_console", return_value=("127.0.0.1", 0)), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            with self.assertRaises(guest.Refused):
                guest.shutdown(self.preview, timeout=0)
        link.send_shutdown.assert_not_called()

    def test_single_submission_and_guest_poweroff_confirmation(self):
        link = MagicMock()
        link.receive.return_value = self.screen
        def send(screen):
            with self.log.open("a") as stream:
                stream.write("GUEST POWERED OFF THE MACHINE\n")
        link.send_shutdown.side_effect = send
        with patch.object(guest, "running_console", side_effect=[("127.0.0.1", 0), ("127.0.0.1", 1)]), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link), \
             patch.object(guest.media, "machine_state", return_value="stopped"):
            result = guest.shutdown(self.preview, timeout=1)
        link.send_shutdown.assert_called_once_with(self.screen)
        self.assertIn("Guest powered off", result)

    def test_unverified_stop_and_timeout_never_retry(self):
        for timeout, expected in [(1, "not confirmed"), (0, "not released")]:
            link = MagicMock()
            link.receive.return_value = self.screen
            with patch.object(guest, "running_console", side_effect=[("127.0.0.1", 0), ("127.0.0.1", 1)]), \
                 patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link), \
                 patch.object(guest.media, "machine_state", return_value="stopped"):
                self.assertIn(expected, guest.shutdown(self.preview, timeout=timeout))
            link.send_shutdown.assert_called_once()

    def test_thumbnail_capture_returns_only_redacted_screen(self):
        link = MagicMock()
        link.receive.return_value = guest.decode_repaint(menu(title="Sign On", attr=0x27, field=eb("SECRET")))
        with patch.object(guest, "target_for", return_value=self.target), \
             patch.object(guest, "running_console", return_value=("127.0.0.1", 1)) as status, \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            capture = guest.capture_preview(self.vm)
        self.assertEqual(capture[:3], (self.target.session, 24, 80))
        self.assertNotIn("SECRET", "\n".join(capture[3]))
        status.assert_called_once_with(self.target, states=("running", "booting", "standby", "paused"))
        link.send_shutdown.assert_not_called()

    def test_thumbnail_capture_refuses_changed_session(self):
        link = MagicMock()
        link.receive.return_value = self.screen
        with patch.object(guest, "target_for", side_effect=[self.target, None]), \
             patch.object(guest, "running_console", return_value=("127.0.0.1", 0)), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            with self.assertRaisesRegex(guest.Refused, "session changed"):
                guest.capture_preview(self.vm)
        link.send_shutdown.assert_not_called()

    def test_read_only_inspection_does_not_send_input(self):
        link = MagicMock()
        link.receive.return_value = self.screen
        with patch.object(guest, "target_for", return_value=self.target), \
             patch.object(guest, "running_console", return_value=("127.0.0.1", 1)), \
             patch.object(guest.socket, "create_connection"), patch.object(guest, "Telnet", return_value=link):
            preview = guest.inspect(self.vm)
        self.assertEqual(preview.clients, 1)
        link.send_shutdown.assert_not_called()


if __name__ == "__main__":
    unittest.main()
