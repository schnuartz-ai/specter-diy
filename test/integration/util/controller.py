import shutil
import json
import time
import socket
import subprocess
import os
import signal
import tempfile

class TCPSocket:
    def __init__(self, port=8787):
        deadline = time.monotonic() + 15
        while True:
            try:
                self.s = socket.create_connection(("127.0.0.1", port), timeout=1)
                self.s.settimeout(None)
                break
            except (ConnectionRefusedError, socket.timeout):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def readline(self, eol=b"\r\n", timeout=3):
        res = b""
        deadline = time.monotonic() + timeout
        while not (eol in res):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.s.settimeout(remaining)
            try:
                raw = self.s.recv(1000)
                if not raw:
                    raise ConnectionError("Simulator closed the connection")
                res += raw
            except socket.timeout:
                break
        return res

    def send(self, cmd):
        cmd = json.dumps([cmd])[1:-1]
        self.s.send(str(cmd).encode()+b"\r\n")
        res = self.readline()

    def query(self, data):
        self.s.send(data)
        return self.readline(eol=b"ACK\r\n")

    def receive(self):
        return self.readline()

class SimController:
    def __init__(self):
        self.started = False
        self.gui = None
        self.usb = None
        try:
            shutil.rmtree("./fs/")
        except:
            pass

    def start(self):
        print("Starting up...")
        # A PIPE that nobody drains eventually blocks the simulator while it
        # logs signing operations. Keep its output without imposing pipe limits.
        self.output = tempfile.TemporaryFile()
        self.proc = subprocess.Popen("../../bin/micropython_unix simulator.py",
                                stdout=self.output, stderr=subprocess.STDOUT,
                                shell=True, preexec_fn=os.setsid)
        time.sleep(1)

    def load(self):
        # command socket
        self.gui = TCPSocket(8787)
        # select PIN
        self.gui.send("")
        # confirm PIN
        self.gui.send("")
        # enter recovery phrase
        self.gui.send(1)
        self.gui.send("abandon "*11+"about")
        # now we can open usb communication
        time.sleep(1)
        self.usb = TCPSocket(8789)

    def shutdown(self):
        print("Shutting down...")
        if self.gui is not None:
            try:
                self.gui.s.send(b"quit\r\n")
                time.sleep(0.3)
            except:
                pass
        try:
            # The simulator may exit after handling the quit command above.
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        self.proc.wait(timeout=10)
        self.output.close()
        time.sleep(1)

    def query(self, data, commands=[]):
        if isinstance(data, str):
            data = data.encode()
        if data[-1:] not in b"\r\n":
            data = data + b"\r\n"
        res = self.usb.query(data)
        assert res == b"ACK\r\n"
        # if we need to confirm anything
        for command in commands:
            sim.gui.send(command)
            time.sleep(0.3)
        res = sim.usb.receive()
        return res.strip()

class BitcoinCore:
    datadir = "./testdir/"
    def __init__(self):
        self.proc = None

    def start(self):
        print("starting Bitcon Core in regtest mode with datadir %s" % self.datadir)
        try:
            shutil.rmtree(self.datadir)
        except:
            pass
        try:
            os.mkdir(self.datadir)
        except:
            pass
        self.proc = subprocess.Popen(
            ["bitcoind", "-datadir=%s" % self.datadir, "-regtest",
             "-fallbackfee=0.0002", "-rpcuser=bitcoin", "-rpcpassword=secret",
             "-rpcport=18778", "-port=18779", "-deprecatedrpc=create_bdb"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def shutdown(self):
        print("shutting down Bitcon Core")
        if self.proc is not None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                self.proc.wait(timeout=10)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                self.proc.wait(timeout=5)
            self.proc = None
        try:
            shutil.rmtree(self.datadir)
        except:
            pass

sim = SimController()
core = BitcoinCore()
