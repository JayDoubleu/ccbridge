from ccbridge import cli, mcp_server


def _bridge(name, requested, thread):
    return {"name": name, "requestedName": requested, "harness": "grok", "cwd": "/nowhere",
            "thread": thread, "watchPid": None, "pid": 1, "socket": "/x"}


def test_lookup_by_requested_name_after_suffix(monkeypatch):
    bridges = [_bridge("grok-demo-2", "grok-demo", "t2"), _bridge("other", "other", "t1")]
    monkeypatch.setattr(mcp_server, "list_bridges", lambda: bridges)
    monkeypatch.setenv("CCBRIDGE_NAME", "grok-demo")
    for key in mcp_server.SESSION_ENV:
        monkeypatch.delenv(key, raising=False)
    assert mcp_server._my_bridge("grok")["name"] == "grok-demo-2"


def test_session_id_wins_over_name(monkeypatch):
    bridges = [_bridge("grok-demo", "grok-demo", "t1"), _bridge("grok-demo-2", "grok-demo", "t2")]
    monkeypatch.setattr(mcp_server, "list_bridges", lambda: bridges)
    monkeypatch.setenv("CCBRIDGE_NAME", "grok-demo")
    monkeypatch.setenv("GROK_SESSION_ID", "t2")
    assert mcp_server._my_bridge("grok")["name"] == "grok-demo-2"


def test_ambiguous_name_finds_nothing(monkeypatch):
    bridges = [_bridge("grok-demo", "grok-demo", "t1"), _bridge("grok-demo-2", "grok-demo", "t2")]
    monkeypatch.setattr(mcp_server, "list_bridges", lambda: bridges)
    monkeypatch.setenv("CCBRIDGE_NAME", "grok-demo")
    for key in mcp_server.SESSION_ENV:
        monkeypatch.delenv(key, raising=False)
    assert mcp_server._my_bridge("grok") is None


def test_thread_lock_is_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "STATE_DIR", str(tmp_path))
    first = cli._thread_lock("thread-1")
    assert first is not None
    import subprocess, sys
    code = (
        "import sys; sys.path.insert(0, 'src'); from ccbridge import cli; "
        f"cli.STATE_DIR = {str(tmp_path)!r}; print(cli._thread_lock('thread-1') is None)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.strip() == "True", out.stderr
    first.close()


def test_name_rule():
    assert cli.NAME_RE.match("grok-demo")
    assert not cli.NAME_RE.match("../escape")
