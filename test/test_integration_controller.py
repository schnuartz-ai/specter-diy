"""Regression tests for bounded simulator socket operations."""
import importlib.util
from pathlib import Path
import socket
import threading
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "integration_controller", Path(__file__).parent / "integration/util/controller.py"
)
controller = importlib.util.module_from_spec(spec)
with patch("shutil.rmtree"):
    spec.loader.exec_module(controller)


class IntegrationSocketTest(unittest.TestCase):
    def test_silent_peer_times_out(self):
        client, peer = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(peer.close)
        connection = controller.TCPSocket.__new__(controller.TCPSocket)
        connection.s = client
        start = time.monotonic()
        self.assertEqual(connection.readline(timeout=0.03), b"")
        self.assertLess(time.monotonic() - start, 1)

    def test_disconnected_peer_does_not_spin(self):
        client, peer = socket.socketpair()
        self.addCleanup(client.close)
        peer.close()
        connection = controller.TCPSocket.__new__(controller.TCPSocket)
        connection.s = client
        with self.assertRaises(ConnectionError):
            connection.readline()

    def test_connection_waits_for_delayed_listener(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        timer = threading.Timer(0.1, listener.listen)
        timer.start()
        self.addCleanup(timer.join)
        connection = controller.TCPSocket(port)
        self.addCleanup(connection.s.close)
        peer, _ = listener.accept()
        self.addCleanup(peer.close)
        peer.sendall(b"READY\r\n")
        self.assertEqual(connection.readline(), b"READY\r\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
