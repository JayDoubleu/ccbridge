import hashlib
import os

from ccbridge import registry


def test_key_path_uses_sha256_of_socket_path():
    sock = "/run/user/1000/cc-socks/1409910.sock"
    path = registry.key_path(1409910, sock)
    digest = hashlib.sha256(sock.encode()).hexdigest()
    assert os.path.basename(path) == f"1409910.{digest}.key"


def test_proc_start_of_this_process():
    value = registry.proc_start(os.getpid())
    assert value is not None and value.isdigit()


def test_proc_start_of_missing_process():
    assert registry.proc_start(2**22 + 12345) is None
