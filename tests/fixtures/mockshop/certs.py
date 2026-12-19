# SPDX-License-Identifier: MIT
"""Throwaway CA and server certificate for the mock shop (needs the ``openssl`` binary; tests skip without it)."""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile

_CACHE: dict = {}


def openssl_available() -> bool:
    return shutil.which("openssl") is not None


def make_certs(hosts: list[str]) -> tuple[str, str, str]:
    """-> (ca_pem, server_cert_pem, server_key_pem). Cached per host list for the process. Files live in a temp dir."""
    key = tuple(sorted(hosts))
    if key in _CACHE:
        return _CACHE[key]
    d = tempfile.mkdtemp(prefix="nimbus-mockshop-certs-")
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    p = lambda n: os.path.join(d, n)
    run = lambda *a: subprocess.run(a, check=True, capture_output=True, cwd=d)
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", p("ca.key"), "-out", p("ca.pem"),
        "-days", "2", "-subj", "/CN=Nimbus Mockshop Test CA", "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", p("srv.key"), "-out", p("srv.csr"), "-subj", "/CN=mockshop.test")
    san = ",".join([f"DNS:{h}" for h in hosts] + ["IP:127.0.0.1"])
    with open(p("ext.cnf"), "w") as f:
        f.write(f"subjectAltName={san}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n")
    run("openssl", "x509", "-req", "-in", p("srv.csr"), "-CA", p("ca.pem"), "-CAkey", p("ca.key"), "-CAcreateserial", "-out", p("srv.pem"), "-days", "2", "-extfile", p("ext.cnf"))
    _CACHE[key] = (p("ca.pem"), p("srv.pem"), p("srv.key"))
    return _CACHE[key]
