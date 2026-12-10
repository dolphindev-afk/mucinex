# Scramjet browser

The address bar and home-page search open websites inside the dolphinssuck workspace using Scramjet. Text searches use DuckDuckGo inside that same view. The browser back, forward, and refresh buttons control the embedded page.

The built-in ad blocker filters common ad-network hosts and hides common ad containers on proxied pages. It is a lightweight local filter, not a subscription to a comprehensive list such as EasyList.

## Run locally

Install the JavaScript dependencies once, then start the site as usual:

```sh
npm install
python3 server.py
```

Node.js 24 or newer and Python 3 are required. The server starts the Wisp transport automatically on `127.0.0.1:5001`; the site defaults to `127.0.0.1:4173`. Set `NODE_BINARY` if Node.js is installed outside `PATH`.

The Wisp transport only accepts connections from this local site, allows HTTP/HTTPS ports 80 and 443, and blocks direct IP, private, loopback, and UDP connections.

## Private messaging

Chat accounts use usernames and passwords. Messages are stored in the SQLite database at `~/.dolphinssuck/messages.sqlite3` by default.

The site defaults to loopback-only HTTP for local development. To allow private-network clients, provide a trusted TLS certificate whose subject alternative name matches the hostname they will use, then start the server with:

```sh
HOST=0.0.0.0 TLS_CERT_FILE=/path/to/certificate.pem TLS_KEY_FILE=/path/to/private-key.pem python3 server.py
```

The server refuses non-loopback HTTP. Clients must use the HTTPS hostname covered by the certificate so browser media permissions and secure WebSocket signaling work. Keep the certificate key and messaging database private. The Wisp transport remains loopback-only; this setting does not expose the Scramjet proxy to other devices.

## Third-party licenses

Scramjet, its controller, and Epoxy Transport are licensed under AGPL-3.0-only. Wisp JS is licensed under LGPL-3.0-or-later. See the license files in their installed `node_modules/@mercuryworkshop/` packages before redistributing this application.
