from ccbridge import cli


def test_first_takes_the_first_set_field():
    data = {"sessionId": "", "conversationId": "c1", "session_id": None}
    assert cli._first(data, cli.SESSION_KEYS) == "c1"


def test_default_name():
    name = cli.default_name("codex", "/home/u/My Project", "01a2432a-d776-76c0-8a0d-f2511e1bb480")
    assert name == "codex-my-project-b480"
