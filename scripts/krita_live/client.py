"""Run the real CLI against one PID-bound, isolated Krita test host."""
from contextlib import redirect_stdout
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

from krita_relay import app
from krita_relay.contract.wire import protocol
from krita_relay.ops_client import OpsClient

from .portable import ROOT


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def private_bytes(pid):
    """Read Windows PROCESS_MEMORY_COUNTERS_EX.PrivateUsage for one process."""
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("other", ctypes.c_size_t * 8), ("private", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    handle = kernel.OpenProcess(0x0410, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not query(handle, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.private
    finally:
        kernel.CloseHandle(handle)


class Client:
    def __init__(self, host, *, cold=False):
        self.host = host
        self.run = host.run
        self.cold = cold
        self.seq = 0
        self.doc_id = None
        self.env = {k: host.env[k] for k in ("KRITA_RELAY_CONFIG_DIR", "KRITA_RELAY_CACHE_DIR", "LOGNAME")}
        hello = self._response(120)
        require(hello["ready"], "Test plugin not ready")
        require(Path(app.__file__).resolve().is_relative_to(ROOT / "cli/src"), "Use an editable checkout")
        self.verify()
        self.record(dict(host=hello, python=sys.version, cold=cold))

    def _response(self, timeout):
        start = time.monotonic()
        file = self.run / f"reply-{self.seq}.json"
        while not file.exists():
            require(self.host.process.poll() is None, "Krita exited before responding")
            if time.monotonic() - start > timeout:
                raise TimeoutError(f"Timeout waiting for {file.name}")
            time.sleep(0.015)
        value = json.loads(file.read_bytes())
        require(value["pid"] == self.host.pid and value["seq"] == self.seq, "Wrong session or message")
        if "error" in value:
            raise RuntimeError(value["error"])
        return value

    def verify(self):
        require(self.host.process.poll() is None, "Test session has exited")
        with patch.dict(os.environ, self.env):
            config = protocol.discovery_path()
        require(config == self.run / "config/bridge.json", "Unexpected discovery path")
        info = json.loads(config.read_bytes())
        name = "krita-relay-" + self.env["LOGNAME"]
        require(info["pid"] == self.host.pid and info["address"] in (name, rf"\\.\pipe\{name}"),
                "Wrong Krita session")

    def request(self, op, **kwargs):
        self.verify()
        self.seq += 1
        path = self.run / f"request-{self.seq}.tmp"
        path.write_text(json.dumps(dict(op=op, **kwargs)), encoding="utf8")
        path.replace(path.with_suffix(".json"))
        return self._response(180)

    def new(self, case, size):
        image = self.request("new", case=case, size=size)
        with patch.dict(os.environ, self.env), OpsClient("qa", protocol.monotonic() + 30) as client:
            state = client.call("status")
        require("local_recolor_v2" in state["features"], "The test Bridge must support v2")
        document, = state["documents"]
        name = document["file_name"]
        require(document["active"] and document["width"] == document["height"] == size, "Wrong canvas")
        require((not name and case != "layers") or
                (case == "layers" and name and Path(name).resolve() == self.run / "layers.kra"), "Unexpected file")
        self.doc_id = document["document_id"]
        require(image["source"] == image["active"], "Source is not active")
        return image

    def inspect(self):
        return self.request("inspect")

    def close(self):
        require(self.request("close")["closed"], "Document did not close")
        self.doc_id = None

    def invoke(self, *args):
        self.verify()
        require(self.doc_id, "No test document")
        argv = [*args, "--doc", self.doc_id, "--timeout", "120"]
        if self.cold:
            env = dict(self.host.env, PYTHONPATH=str(ROOT / "cli/src"))
            start = time.perf_counter()
            result = subprocess.run([sys.executable, "-B", "-m", "krita_relay", *argv],
                                    cwd=self.run, env=env, capture_output=True, timeout=135)
            duration = time.perf_counter() - start
            output, code = result.stdout, result.returncode
        else:
            with patch.dict(os.environ, self.env), redirect_stdout(io.StringIO()) as buffer:
                start = time.perf_counter()
                code = app.main(argv)
                duration = time.perf_counter() - start
                output = buffer.getvalue()
        reply = json.loads(output)
        require(reply["ok"] == (code == 0), "Inconsistent CLI exit status")
        return reply, round(duration * 1000, 2)

    def call(self, *args):
        reply, ms = self.invoke(*args)
        require(reply["ok"], str(reply.get("error")))
        return reply["result"], ms

    def memory(self):
        return private_bytes(self.host.pid)

    def record(self, entry):
        line = json.dumps(entry, ensure_ascii=False, allow_nan=False)
        with (self.run / "measurements.jsonl").open("a", encoding="utf8") as out:
            print(line, file=out)
        print(line, flush=True)
