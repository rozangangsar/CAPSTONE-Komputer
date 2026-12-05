"""Exercise discovery and the production receiver over real loopback sockets."""
import binascii
import json
import socket
import time
import unittest
from acquisition import Receiver, SAMPLE_V1
from test_acquisition import wait_for

def frame(side, seq):
    data = SAMPLE_V1.pack(0x5349, 1, side, 5, 8, 50, seq, seq*20000,
                          *range(8), *([0]*6), 0)
    return data[:-2] + binascii.crc_hqx(data[:-2], 0xffff).to_bytes(2, "little")

class TcpReceiverTests(unittest.TestCase):
    def test_discover_fragment_coalesce_reconnect_and_clock(self):
        from contextlib import ExitStack
        collector = Receiver()
        with ExitStack() as stack:
            port = collector.start("127.0.0.1", 0)
            stack.callback(collector.stop)
            host = ("127.0.0.1", port)
            for side, ip in enumerate(["127.0.0.2", "127.0.0.3"]):
                control = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                control.bind((ip, port))
                control.settimeout(2)
                control.sendto(b"SI-DISC1", host)
                self.assertEqual(control.recv(64), b"SI-TCP1")
                def open_stream():
                    return stack.enter_context(socket.create_connection(host, timeout=2, source_address=(ip, 0)))
                stream = open_stream()
                first = frame(side, 0)
                stream.sendall(first[:9])
                time.sleep(0.03)
                stream.sendall(first[9:] + frame(side, 1))
                req = json.loads(control.recv(1024))
                foot = ("left","right")[side]
                reply = dict(v=1, type="sync_reply", nonce=req["nonce"], h1_us=req["h1_us"],
                             foot=foot, device_id="SmartInsole-"+foot.title(), boot_id="aabbccdd",
                             e2_us=20000, e3_us=20005, t_us=20005)
                control.sendto(json.dumps(reply).encode(), host)
                wait_for(lambda: collector.devices[foot]["clock"] is not None)
                stream.close()
                stream = open_stream()
                stream.sendall(frame(side, 2))
                wait_for(lambda: collector.devices[foot]["rows"] == 3)
            self.assertEqual(collector.stats["valid"], 6)
            self.assertEqual(collector.stats["gaps"], 0)
            stream.sendall(bytes(50))
            wait_for(lambda: collector.stats["invalid"] == 1)

if __name__ == "__main__":
    unittest.main()
