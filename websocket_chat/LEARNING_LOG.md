## Project: WebSocket Chat (FastAPI)

    - Interview prep: the JD asks for "WebSockets and real-time backend
      integrations". A standalone FastAPI app in its own folder; TodoApp is
      not touched.
    - New branch from main in the FastAPI repo:
        cd C:\Users\scman\Documents\fastapi
        git checkout -b websocket-chat main
    - Folder layout:
        fastapi/
        ├── TodoApp/           <- untouched
        └── websocket_chat/    <- this project
            └── main.py
    - Why FastAPI and not Django: FastAPI runs on ASGI and supports
      WebSockets out of the box (@app.websocket). Django needs Django
      Channels (channels + daphne, ASGI, consumers, routing, Redis channel
      layer).

## Venv and VS Code interpreter

    - The repo's venv fastapienv already has fastapi, uvicorn and websockets
      (fastapinv and fastenv are empty venvs).
    - Uvicorn needs the websockets package to accept WebSocket connections;
      without it the /ws connection fails.
    - Red underline under "from fastapi import ..." = VS Code was using
      anaconda3, which has no fastapi. Fix:
        Ctrl+Shift+P -> Python: Select Interpreter -> Enter interpreter path...
        C:\Users\scman\Documents\fastapi\fastapienv\Scripts\python.exe
    - Run:
        cd C:\Users\scman\Documents\fastapi
        fastapienv\Scripts\activate
        cd websocket_chat
        uvicorn main:app --reload

## Step 1: Echo WebSocket

    - main.py, the server side:
        from fastapi import FastAPI, WebSocket, WebSocketDisconnect
        from fastapi.responses import HTMLResponse

        app = FastAPI()

        @app.websocket("/ws")
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()                 # complete the handshake
            try:
                while True:                          # connection stays open
                    data = await websocket.receive_text()
                    await websocket.send_text(f"Echo: {data}")
            except WebSocketDisconnect:              # browser tab closed / refreshed
                print("Client disconnected")
    - @app.websocket("/ws") = a WebSocket route, like @app.get for HTTP.
      WebSocket is the connection object (like Request for HTTP).
    - accept() = the handshake. The browser sends GET /ws with the header
      Upgrade: websocket; the server answers 101 Switching Protocols. From
      then on it is not HTTP anymore: one open, full-duplex (both sides can
      send any time) TCP connection.
    - while True: unlike a REST endpoint, the function does not return after
      one reply. It lives as long as the connection.
    - await receive_text() does not block the server: while this client is
      silent, the event loop serves other clients. This is why async matters
      for real-time.
    - WebSocketDisconnect is raised when the client goes away (tab closed or
      refreshed).
    - The browser client (the html string, served by GET /):
        const ws = new WebSocket("ws://localhost:8000/ws");  // open ONE connection
        ws.onmessage = (event) => { ... };                    // server pushed something
        ws.send(input.value);                                 // send on the same connection
      ws:// = plain WebSocket, wss:// = over TLS (like http / https).
    - GET / returns the page:
        @app.get("/")
        async def get():
            return HTMLResponse(html)
    - HTTP vs WebSocket:
        HTTP       request -> response, then done; only the client starts
        WebSocket  one connection stays open; the server can push any time
    - Checked with a Python client:
        send "hello"  -> "Echo: hello"
        server log:   "WebSocket /ws" [accepted], connection open
    - In the browser (F12 -> Network), two requests:
        localhost   200  document    normal HTTP GET for the page, done in 314 ms
        ws          101  websocket   the handshake; Time = "Pending"
    - "Pending" = the connection is still open. An HTTP request finishes and
      gets a time; a WebSocket stays open until the tab closes.
    - Initiator (index):11 = opened by line 11 of the page, the
      new WebSocket("ws://localhost:8000/ws") line.

![DevTools Network: localhost 200, ws 101 websocket Pending](screenshots/step1-devtools-ws-101.png)

    - Sent "hi" -> the page shows "Echo: hi". Click the ws row -> Messages
      tab, the frames on the open connection:
        ⬆ hi         Length 2   client -> server (green)
        ⬇ Echo: hi   Length 8   server -> client
    - Two messages, no new rows in the request list: both went over the same
      ws connection, no new HTTP request.

![DevTools ws -> Messages: hi up, Echo: hi down](screenshots/step1-devtools-ws-messages.png)

    - The localhost row -> Headers, the page itself is plain HTTP:
        Request Method   GET
        Status Code      200 OK
        Content-Type     text/html; charset=utf-8   (HTMLResponse)
        Content-Length   787                        (the html string)
        Server           uvicorn
    - The page is served once over HTTP; after that, all messages go over the
      WebSocket.

![DevTools localhost -> Headers: GET 200 OK, text/html, Server uvicorn](screenshots/step1-devtools-page-headers.png)

## Helpful resources

    - FastAPI WebSockets:
        https://fastapi.tiangolo.com/advanced/websockets/
    - MDN, WebSocket API (browser side):
        https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API
