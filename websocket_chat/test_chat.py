import asyncio

import main
import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient


def start_app(monkeypatch):
    # No Redis in tests: a plain list plays the stream. publish appends to it
    # and broadcasts to this server's tabs; read_history reads from it; the
    # Redis listener does nothing (like override_get_db in TodoApp)
    stream: list[tuple[str, dict]] = []

    async def fake_publish(text: str):
        entry_id = f"{len(stream) + 1}-0"
        stream.append((entry_id, {"text": text}))
        await main.manager.broadcast(main.chat(entry_id, text))

    async def fake_read_history(after_id: str):
        return [(i, f) for i, f in stream if main.stream_id_after(i, after_id)]

    async def fake_listener():
        pass

    monkeypatch.setattr(main, "publish", fake_publish)
    monkeypatch.setattr(main, "read_history", fake_read_history)
    monkeypatch.setattr(main, "redis_listener", fake_listener)

    with TestClient(main.app) as test_client:  # "with" runs the lifespan
        yield test_client
    main.manager.active_connections.clear()     # clean state for the next test
    main.manager.last_seen.clear()


@pytest.fixture
def client(monkeypatch):
    yield from start_app(monkeypatch)


@pytest.fixture
def fast_heartbeat_client(monkeypatch):
    # Patch BEFORE the app starts: the reaper reads REAPER_INTERVAL when it
    # goes to sleep, so patching inside the test would be too late
    monkeypatch.setattr(main, "HEARTBEAT_TIMEOUT", 0.2)
    monkeypatch.setattr(main, "REAPER_INTERVAL", 0.05)
    yield from start_app(monkeypatch)


def get_token(client, username, password):
    response = client.post("/login", json={"username": username, "password": password})
    return response.json()["access_token"]


def text(ws) -> str:
    return ws.receive_json()["text"]                # every message is JSON now


# ---------- HTTP: /login ----------

def test_login_ok(client):
    response = client.post("/login", json={"username": "alice", "password": "alice123"})
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"


def test_login_wrong_password(client):
    response = client.post("/login", json={"username": "alice", "password": "nope"})
    assert response.status_code == 401
    assert response.json() == {"detail": "Wrong username or password"}


# ---------- WebSocket: auth ----------

def test_ws_rejected_without_token(client):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws"):
        pass
    assert exc.value.code == 1008                 # WS_1008_POLICY_VIOLATION


def test_ws_rejected_with_bad_token(client):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws?token=bad-token"):
        pass
    assert exc.value.code == 1008


# ---------- WebSocket: chat ----------

def test_ws_send_and_receive(client):
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}") as ws:
        assert ws.receive_json() == {"type": "info", "text": "Connected to server A"}
        joined = ws.receive_json()
        assert joined["type"] == "chat"
        assert joined["text"] == "alice joined the chat (server A)"
        assert joined["id"] == "1-0"                 # chat messages carry a stream ID

        ws.send_text("hi")
        assert text(ws) == "You wrote: hi"
        assert text(ws) == "alice says: hi (via server A)"


def test_ws_broadcast_to_other_user(client):
    alice_token = get_token(client, "alice", "alice123")
    bob_token = get_token(client, "bob", "bob123")

    with client.websocket_connect(f"/ws?token={alice_token}") as alice:
        text(alice)                                   # Connected to server A
        text(alice)                                   # alice joined

        with client.websocket_connect(f"/ws?token={bob_token}") as bob:
            assert text(alice) == "bob joined the chat (server A)"
            text(bob)                                 # Connected to server A
            text(bob)                                 # bob joined

            bob.send_text("hi alice")
            assert text(bob) == "You wrote: hi alice"           # personal: only bob
            assert text(alice) == "bob says: hi alice (via server A)"

        # bob's "with" ended -> his socket closed -> alice is told
        assert text(alice) == "bob left the chat (server A)"


# ---------- WebSocket: heartbeat ----------

def test_ping_gets_pong_and_is_not_broadcast(client):
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}") as ws:
        text(ws)                                      # Connected to server A
        text(ws)                                      # alice joined

        ws.send_text(main.PING)
        assert ws.receive_json() == main.PONG         # only the pong, no "says"

        ws.send_text("hi")                            # next message is the chat one
        assert text(ws) == "You wrote: hi"


def test_silent_client_is_closed_by_reaper(fast_heartbeat_client):
    client = fast_heartbeat_client
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}") as ws:
        text(ws)                                      # Connected to server A
        text(ws)                                      # alice joined
        # Send nothing: the reaper should close us with 4000
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4000
    assert exc.value.reason == "heartbeat timeout"
    assert main.manager.active_connections == []


# ---------- WebSocket: reconnect + replay ----------

def test_reconnect_replays_missed_messages(client):
    alice_token = get_token(client, "alice", "alice123")
    bob_token = get_token(client, "bob", "bob123")

    with client.websocket_connect(f"/ws?token={alice_token}") as alice:
        text(alice)                                   # Connected
        text(alice)                                   # alice joined (1-0)

        with client.websocket_connect(f"/ws?token={bob_token}") as bob:
            text(alice)                               # bob joined (2-0)
            text(bob)                                 # Connected
            last_id = bob.receive_json()["id"]        # bob joined: the last ID bob saw
        text(alice)                                   # bob left (3-0)

        alice.send_text("are you there?")             # bob is offline now
        text(alice)                                   # You wrote
        text(alice)                                   # alice says (4-0)

        with client.websocket_connect(f"/ws?token={bob_token}&last_id={last_id}") as bob:
            assert text(bob) == "Connected to server A"
            missed = [bob.receive_json(), bob.receive_json()]
            assert [m["text"] for m in missed] == [
                "bob left the chat (server A)",
                "alice says: are you there? (via server A)",
            ]
            assert all(m["replay"] for m in missed)   # marked as replayed
            back = bob.receive_json()                 # then live again
            assert back["text"] == "bob joined the chat (server A)"
            assert back["replay"] is False


def test_bad_last_id_is_ignored(client):
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}&last_id=garbage") as ws:
        assert text(ws) == "Connected to server A"
        assert text(ws) == "alice joined the chat (server A)"   # no replay, no crash


def test_live_message_during_replay_is_buffered_not_lost_or_doubled(monkeypatch):
    # Unit test of the race replay() guards against: history = 1-0, 2-0;
    # while we send history, live messages 2-0 (already in history) and 3-0
    # arrive. Expect 1, 2, 3: in order, 2 only once, 3 not lost.
    class FakeSocket:
        def __init__(self):
            self.sent = []
            self.state = type("State", (), {})()
            self.state.replaying = True
            self.state.buffer = []

        async def send_json(self, message):
            self.sent.append(message["id"])
            if message["id"] == "1-0":                # a broadcast lands mid-replay
                await main.manager.broadcast(main.chat("2-0", "two"))
                await main.manager.broadcast(main.chat("3-0", "three"))

    async def fake_read_history(after_id):
        return [("1-0", {"text": "one"}), ("2-0", {"text": "two"})]

    monkeypatch.setattr(main, "read_history", fake_read_history)
    socket = FakeSocket()
    main.manager.active_connections.append(socket)
    try:
        asyncio.run(main.replay(socket, "0-0"))
    finally:
        main.manager.active_connections.remove(socket)

    assert socket.sent == ["1-0", "2-0", "3-0"]
    assert socket.state.replaying is False
