# NetChat — Multi-Room TCP Chat Server with Admin Controls

A Computer Networks Lab project built in pure Python standard library (`socket`, `threading`, `ssl`, `json`, `http.server`), inspired by the TCP socket chat room tutorials and extended with **multiple chat rooms**, **private messaging**, **role-based admin moderation**, **TLS 1.3 transport encryption**, and a **secure HTTPS Web Gateway** so anyone can join from **Android, iOS, or Desktop browsers** with zero installs.

---

## Features & Connection to the Reference Videos

1. **TCP/IP Client-Server Sockets (`socket`) + TLS/SSL (`ssl`)** — Built on `AF_INET` + `SOCK_STREAM` wrapped with TLS 1.2+ (`ssl.SSLContext`) using `certs/server.crt` and `certs/server.key`, plus newline-delimited JSON framing (`PacketReader`) to handle TCP message boundaries cleanly.
2. **Multithreaded Server (`threading`)** — Each connected client is handled in its own daemon thread with `threading.RLock()` protecting shared rooms, sessions, and ban lists.
3. **Multi-Room Channels** — Ships with `#general`, `#study`, and `#random`, plus `/create <room>` and `/join <room>` so messages are isolated per room.
4. **Private Direct Messaging** — Send 1-on-1 messages across rooms with `/dm <user> <message>` or the UI's **Private Message (DM)** button.
5. **Admin Authentication & Moderation** — Password-protected admin login (`admin123` by default) with `/kick`, `/ban` (persisted to `bans.txt`), `/unban`, `/mute`, `/unmute`, and `/announce`.
6. **Clean Linear/Vercel-Style UI + Mobile Web Join** — Desktop windows open in frameless Edge App Mode (`msedge --app=...`), while `web_gateway.py` exposes an **HTTPS Web Gateway (`:8443`)** with `HttpOnly; SameSite=Strict; Secure` session cookies, optional Join Access Code, rate limiting, CSP headers, and an offline **QR Code** in the Server Dashboard for instant Android/iOS browser joins.

---

## Project Structure

| File | Responsibility |
| --- | --- |
| `protocol.py` | Shared defaults, `send_packet()`, `PacketReader` (TCP stream framing), SSL/TLS context builders, and `get_local_ip()`. |
| `certs/server.crt`, `certs/server.key` | Self-signed X.509 certificate and RSA private key for TLS transport encryption. |
| `server.py` | `ChatServer` class, client login handshake, room isolation, command parser, moderation API, and CLI runner. |
| `web_gateway.py` | Multi-session HTTPS Web Gateway bridging Android/iOS/Desktop browsers to `ChatServer`. |
| `qr_svg.py` | Pure-Python offline ISO-18004 QR Code SVG generator for mobile join links. |
| `ui_launcher.py` | Launches the UI in frameless Microsoft Edge / Chrome App Mode (with browser fallback) and cleans up temp profiles. |
| `client_gui.py` | Local HTTP/SSE + TCP socket bridge serving `web/client.html`. |
| `server_gui.py` | Local HTTP/SSE + `ChatServer` + `WebGateway` control bridge serving `web/server.html`. |
| `web/client.html` | Responsive dark/light Client UI (desktop 3-pane + mobile slide-over drawers). |
| `web/server.html` | Operations console Server Dashboard UI with Share / Mobile QR modal. |
| `test_server.py` | `unittest` integration suite verifying login, rooms, DMs, mute, kick, ban persistence, unban, and TLS. |
| `test_gateway.py` | `unittest` suite verifying HTTPS headers, join codes, `HttpOnly` cookies, rate limits, SSE, and QR SVGs. |

---

## How to Run

> Requires Python 3.10+ (uses only built-in standard library modules — no `pip install` needed).

### Option A: Using the Server Dashboard (Recommended for Lab Demo)
1. Start the server dashboard (auto-starts the TCP/TLS server on `:55555` and the HTTPS Web Gateway on `:8443`):
   ```bash
   python server_gui.py
   ```
2. Click **+ New Client** for local desktop windows, or click **Share / Mobile** to scan the QR code from **Android / iOS / another laptop** on the same Wi-Fi (`https://<LAN-IP>:8443`). You can optionally set a **Join Access Code** right inside that modal.
3. To allow friends on **another network / mobile data** to join via browser, expose the HTTPS gateway with one command:
   ```bash
   cloudflared tunnel --url https://localhost:8443 --no-tls-verify
   ```
   *(or `ngrok http https://localhost:8443`)* and share the generated public `https://...` URL.

### Option B: Using the CLI Server
```bash
python server.py --host 0.0.0.0 --port 55555 --password admin123
```
*(Pass `--no-tls` to run unencrypted plaintext TCP if you want to compare plaintext vs. encrypted packets in Wireshark.)*
Then launch clients:
```bash
python client_gui.py
```

---

## Chat Commands

| Command | Description | Role |
| --- | --- | --- |
| `/help` | Show available commands | Everyone |
| `/rooms` | List all rooms and member counts | Everyone |
| `/users` | List members in your current room | Everyone |
| `/join <room>` | Switch to an existing room | Everyone |
| `/create <room>` | Create and join a new room | Everyone |
| `/dm <user> <msg>` | Send a private direct message | Everyone |
| `/kick <user> [reason]` | Disconnect a user from the server | Admin |
| `/ban <user> [reason]` | Ban & disconnect a user (saved to `bans.txt`) | Admin |
| `/unban <user>` | Remove a user from the ban list | Admin |
| `/mute <user>` | Prevent a user from sending room messages | Admin |
| `/unmute <user>` | Restore a muted user's ability to chat | Admin |
| `/announce <msg>` | Broadcast a global announcement to all rooms | Admin |

---

## Running Automated Tests

```bash
python test_server.py
python test_gateway.py
```

---

## Computer Networks Viva Quick-Reference

- **Why TCP (`SOCK_STREAM`) instead of UDP (`SOCK_DGRAM`)?**  
  Chat requires reliable, in-order, error-checked delivery. TCP guarantees no dropped or reordered messages.
- **How do you solve TCP message framing (sticky/split packets)?**  
  Because TCP is a byte stream rather than a message stream, `protocol.py` appends `\n` to every JSON packet and `PacketReader` buffers incoming `recv(4096)` chunks until a full newline-delimited frame arrives.
- **Why use multithreading on the server?**  
  `socket.accept()` and `socket.recv()` are blocking calls. Running each client in its own thread allows concurrent full-duplex communication across many clients without freezing the server.
- **How is shared state kept safe across threads?**  
  All mutations to `clients`, `rooms`, and `banned_users` in `ChatServer` are synchronized with a `threading.RLock()`.
- **How does the UI talk to the Python TCP socket?**  
  Each client/server UI runs locally over `http.server` + Server-Sent Events (`EventSource`), while `client_gui.py` and `server_gui.py` maintain the actual Python TCP sockets (`socket.AF_INET`, `socket.SOCK_STREAM`) in background threads.
- **How does TLS / SSL transport encryption work here?**  
  After the TCP 3-way handshake, `server.py` wraps each accepted socket with `ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).wrap_socket(...)` using `certs/server.crt` and `certs/server.key`, and the client wraps its socket with `ssl.PROTOCOL_TLS_CLIENT`. All JSON chat packets are encrypted with TLS 1.2/1.3 (e.g., `TLS_AES_256_GCM_SHA384`), so a packet sniffer like Wireshark only sees ciphertext (`Application Data`) instead of readable chat messages.
- **How can you demonstrate TLS live in Wireshark during the lab?**  
  Toggle **TLS: OFF** (or run `python server.py --no-tls`) and capture loopback/Wi-Fi traffic on port `55555` to show plaintext JSON, then toggle **TLS: ON** and reconnect to show encrypted TLS records.
