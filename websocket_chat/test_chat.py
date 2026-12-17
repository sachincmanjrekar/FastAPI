import main
import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient


def start_app(monkeypatch):
    # No Redis in tests: publish goes straight to this server's tabs,
    # and the Redis listener does nothing (like override_get_db in TodoApp)
    async def fake_publish(message: str):
        await main.manager.broadcast(message)

    async def fake_listener():
        pass

    monkeypatch.setattr(main, "publish", fake_publish)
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
        assert ws.receive_text() == "Connected to server A"
        assert ws.receive_text() == "alice joined the chat (server A)"

        ws.send_text("hi")
        assert ws.receive_text() == "You wrote: hi"
        assert ws.receive_text() == "alice says: hi (via server A)"


def test_ws_broadcast_to_other_user(client):
    alice_token = get_token(client, "alice", "alice123")
    bob_token = get_token(client, "bob", "bob123")

    with client.websocket_connect(f"/ws?token={alice_token}") as alice:
        alice.receive_text()                              # Connected to server A
        alice.receive_text()                              # alice joined

        with client.websocket_connect(f"/ws?token={bob_token}") as bob:
            assert alice.receive_text() == "bob joined the chat (server A)"
            bob.receive_text()                            # Connected to server A
            bob.receive_text()                            # bob joined

            bob.send_text("hi alice")
            assert bob.receive_text() == "You wrote: hi alice"     # personal: only bob
            assert alice.receive_text() == "bob says: hi alice (via server A)"

        # bob's "with" ended -> his socket closed -> alice is told
        assert alice.receive_text() == "bob left the chat (server A)"


# ---------- WebSocket: heartbeat ----------

def test_ping_gets_pong_and_is_not_broadcast(client):
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}") as ws:
        ws.receive_text()                                 # Connected to server A
        ws.receive_text()                                 # alice joined

        ws.send_text(main.PING)
        assert ws.receive_text() == main.PONG             # only the pong, no "says"

        ws.send_text("hi")                                # next message is the chat one
        assert ws.receive_text() == "You wrote: hi"


def test_silent_client_is_closed_by_reaper(fast_heartbeat_client):
    client = fast_heartbeat_client
    token = get_token(client, "alice", "alice123")
    with client.websocket_connect(f"/ws?token={token}") as ws:
        ws.receive_text()                                 # Connected to server A
        ws.receive_text()                                 # alice joined
        # Send nothing: the reaper should close us with 4000
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4000
    assert exc.value.reason == "heartbeat timeout"
    assert main.manager.active_connections == []
