import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import struct
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path


SESSION_COOKIE = "dolphin_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
PASSWORD_ROUNDS = 310_000
MAX_MESSAGE_LENGTH = 4_000
MAX_PUBLIC_CHANNEL_NAME_LENGTH = 32
MAX_WEBSOCKET_MESSAGE_LENGTH = 64_000
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class MessagingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class MessagingService:
    def __init__(self, database_path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._clients = {}
        self._clients_lock = threading.Lock()
        self._auth_attempts = {}
        self._auth_attempts_lock = threading.Lock()
        self._registration_attempts = {}
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE TABLE IF NOT EXISTS contact_requests (
                    id INTEGER PRIMARY KEY,
                    requester_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'accepted')),
                    created_at INTEGER NOT NULL,
                    UNIQUE(requester_id, recipient_id),
                    CHECK(requester_id != recipient_id)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY,
                    sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    body TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS messages_conversation
                    ON messages(sender_id, recipient_id, id);
                CREATE TABLE IF NOT EXISTS public_channels (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS public_messages (
                    id INTEGER PRIMARY KEY,
                    channel_id INTEGER NOT NULL REFERENCES public_channels(id) ON DELETE CASCADE,
                    sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    body TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS public_messages_channel
                    ON public_messages(channel_id, id);
                """
            )
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))
            connection.execute(
                "INSERT OR IGNORE INTO public_channels(name, created_by, created_at) VALUES ('general', NULL, ?)",
                (int(time.time()),),
            )

    @staticmethod
    def _password_hash(password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)

    @staticmethod
    def _normalize_username(username):
        if not isinstance(username, str):
            raise MessagingError(400, "Enter a username.")
        username = username.strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
            raise MessagingError(400, "Usernames must be 3–24 characters: letters, numbers, or underscores.")
        return username

    @staticmethod
    def _validate_password(password):
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise MessagingError(400, "Passwords must be between 12 and 256 characters.")

    @staticmethod
    def _normalize_public_channel_name(name):
        if not isinstance(name, str):
            raise MessagingError(400, "Enter a public channel name.")
        name = name.strip()
        if not 1 <= len(name) <= MAX_PUBLIC_CHANNEL_NAME_LENGTH or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9 _-]*", name
        ):
            raise MessagingError(
                400,
                "Channel names must start with a letter or number and contain only letters, numbers, spaces, underscores, or hyphens (up to 32 characters).",
            )
        return name

    def _check_auth_rate(self, address):
        now = time.monotonic()
        with self._auth_attempts_lock:
            attempts = [at for at in self._auth_attempts.get(address, []) if now - at < 600]
            if len(attempts) >= 10:
                self._auth_attempts[address] = attempts
                raise MessagingError(429, "Too many sign-in attempts. Try again in ten minutes.")
            self._auth_attempts[address] = attempts

    def _record_auth_failure(self, address):
        with self._auth_attempts_lock:
            self._auth_attempts.setdefault(address, []).append(time.monotonic())

    def _check_registration_rate(self, address):
        now = time.monotonic()
        with self._auth_attempts_lock:
            attempts = [at for at in self._registration_attempts.get(address, []) if now - at < 3600]
            if len(attempts) >= 5:
                self._registration_attempts[address] = attempts
                raise MessagingError(429, "Too many accounts were created from this network. Try again later.")
            attempts.append(now)
            self._registration_attempts[address] = attempts

    @staticmethod
    def _new_session(connection, user_id):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        connection.execute(
            "INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, user_id, int(time.time()) + SESSION_SECONDS),
        )
        return token

    def register(self, username, password, remote_address):
        username = self._normalize_username(username)
        self._validate_password(password)
        self._check_registration_rate(remote_address)
        self._check_auth_rate(remote_address)
        salt = secrets.token_bytes(16)
        password_hash = self._password_hash(password, salt)
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO users(username, salt, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (username, salt, password_hash, int(time.time())),
                )
                user_id = cursor.lastrowid
                token = self._new_session(connection, user_id)
        except sqlite3.IntegrityError:
            raise MessagingError(409, "That username is already taken.") from None
        return {"id": user_id, "username": username}, token

    def login(self, username, password, remote_address):
        self._check_auth_rate(remote_address)
        if not isinstance(username, str) or not isinstance(password, str):
            raise MessagingError(400, "Enter your username and password.")
        if len(password) > 256:
            raise MessagingError(400, "Passwords cannot exceed 256 characters.")
        with self._connect() as connection:
            user = connection.execute(
                "SELECT id, username, salt, password_hash FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
            salt = user["salt"] if user else bytes(16)
            expected = user["password_hash"] if user else bytes(32)
            actual = self._password_hash(password[:256], salt)
            if not user or not hmac.compare_digest(actual, expected):
                self._record_auth_failure(remote_address)
                raise MessagingError(401, "The username or password is incorrect.")
            token = self._new_session(connection, user["id"])
        with self._auth_attempts_lock:
            self._auth_attempts.pop(remote_address, None)
        return {"id": user["id"], "username": user["username"]}, token

    def user_for_cookie(self, cookie_header):
        if not cookie_header:
            return None
        token = None
        for part in cookie_header.split(";"):
            name, separator, value = part.strip().partition("=")
            if separator and name == SESSION_COOKIE:
                token = value
                break
        if not token or len(token) > 128:
            return None
        token_hash = hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest()
        with self._connect() as connection:
            user = connection.execute(
                """
                SELECT users.id, users.username
                FROM sessions JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, int(time.time())),
            ).fetchone()
        return dict(user) if user else None

    def logout(self, cookie_header):
        token = None
        for part in (cookie_header or "").split(";"):
            name, separator, value = part.strip().partition("=")
            if separator and name == SESSION_COOKIE:
                token = value
                break
        if token:
            token_hash = hashlib.sha256(token.encode("ascii", errors="ignore")).hexdigest()
            with self._connect() as connection:
                session = connection.execute(
                    "SELECT user_id FROM sessions WHERE token_hash = ?", (token_hash,)
                ).fetchone()
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            if session:
                with self._clients_lock:
                    clients = list(self._clients.get(session["user_id"], ()))
                for client in clients:
                    try:
                        self._send_websocket_frame(client, struct.pack("!H", 1008), opcode=8)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass

    @staticmethod
    def session_cookie(token, secure):
        flags = "; HttpOnly; SameSite=Strict; Path=/; Max-Age=" + str(SESSION_SECONDS)
        if secure:
            flags += "; Secure"
        return f"{SESSION_COOKIE}={token}{flags}"

    @staticmethod
    def clear_session_cookie(secure):
        flags = "; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        if secure:
            flags += "; Secure"
        return SESSION_COOKIE + "=" + flags

    def _require_user(self, user_id, username):
        if not isinstance(username, str):
            raise MessagingError(400, "Choose a username.")
        with self._connect() as connection:
            user = connection.execute(
                "SELECT id, username FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
        if not user:
            raise MessagingError(404, "That user does not exist.")
        if user["id"] == user_id:
            raise MessagingError(400, "You cannot add yourself.")
        return user

    @staticmethod
    def _is_contact(connection, user_id, other_id):
        return connection.execute(
            """
            SELECT 1 FROM contact_requests
            WHERE status = 'accepted'
              AND ((requester_id = ? AND recipient_id = ?)
                OR (requester_id = ? AND recipient_id = ?))
            """,
            (user_id, other_id, other_id, user_id),
        ).fetchone() is not None

    def request_contact(self, user_id, username):
        contact = self._require_user(user_id, username)
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT status FROM contact_requests
                WHERE (requester_id = ? AND recipient_id = ?)
                   OR (requester_id = ? AND recipient_id = ?)
                """,
                (user_id, contact["id"], contact["id"], user_id),
            ).fetchone()
            if existing:
                if existing["status"] == "accepted":
                    raise MessagingError(409, "You are already contacts.")
                raise MessagingError(409, "A contact request is already pending.")
            connection.execute(
                """
                INSERT INTO contact_requests(requester_id, recipient_id, status, created_at)
                VALUES (?, ?, 'pending', ?)
                """,
                (user_id, contact["id"], int(time.time())),
            )
        self.broadcast_user(
            contact["id"],
            {"type": "contact_request", "from": {"id": user_id, "username": self.username_for_id(user_id)}},
        )
        return {"status": "pending", "username": contact["username"]}

    def respond_contact(self, user_id, username, accepted):
        contact = self._require_user(user_id, username)
        with self._connect() as connection:
            request = connection.execute(
                """
                SELECT id FROM contact_requests
                WHERE requester_id = ? AND recipient_id = ? AND status = 'pending'
                """,
                (contact["id"], user_id),
            ).fetchone()
            if not request:
                raise MessagingError(404, "There is no pending request from that user.")
            if accepted:
                connection.execute(
                    "UPDATE contact_requests SET status = 'accepted' WHERE id = ?",
                    (request["id"],),
                )
            else:
                connection.execute("DELETE FROM contact_requests WHERE id = ?", (request["id"],))
        event = {
            "type": "contact_status",
            "username": self.username_for_id(user_id),
            "status": "accepted" if accepted else "declined",
        }
        self.broadcast_user(contact["id"], event)
        self.broadcast_user(user_id, {"type": "contacts_changed"})
        return {"status": event["status"], "username": contact["username"]}

    def username_for_id(self, user_id):
        with self._connect() as connection:
            user = connection.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        return user["username"] if user else ""

    def contacts(self, user_id):
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT users.id, users.username, requests.status, requests.requester_id,
                       CASE WHEN requests.requester_id = ? THEN 'outgoing' ELSE 'incoming' END AS direction
                FROM contact_requests AS requests
                JOIN users ON users.id = CASE
                    WHEN requests.requester_id = ? THEN requests.recipient_id
                    ELSE requests.requester_id
                END
                WHERE (requests.requester_id = ? OR requests.recipient_id = ?)
                ORDER BY users.username COLLATE NOCASE
                """,
                (user_id, user_id, user_id, user_id),
            ).fetchall()
        online_ids = self.online_user_ids()
        contacts = []
        requests = []
        for row in rows:
            item = {"id": row["id"], "username": row["username"]}
            if row["status"] == "accepted":
                item["online"] = row["id"] in online_ids
                contacts.append(item)
            else:
                item["direction"] = row["direction"]
                requests.append(item)
        return {"contacts": contacts, "requests": requests}

    def messages(self, user_id, username):
        contact = self._require_user(user_id, username)
        with self._connect() as connection:
            if not self._is_contact(connection, user_id, contact["id"]):
                raise MessagingError(403, "Add this person as a contact before messaging.")
            rows = connection.execute(
                """
                SELECT messages.id, sender.username AS sender, recipient.username AS recipient,
                       messages.body, messages.created_at
                FROM messages
                JOIN users AS sender ON sender.id = messages.sender_id
                JOIN users AS recipient ON recipient.id = messages.recipient_id
                WHERE (messages.sender_id = ? AND messages.recipient_id = ?)
                   OR (messages.sender_id = ? AND messages.recipient_id = ?)
                ORDER BY messages.id DESC LIMIT 100
                """,
                (user_id, contact["id"], contact["id"], user_id),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def send_message(self, user_id, recipient_username, body):
        if not isinstance(body, str):
            raise MessagingError(400, "Message text is required.")
        body = body.strip()
        if not body or len(body) > MAX_MESSAGE_LENGTH:
            raise MessagingError(400, "Messages must contain 1–4000 characters.")
        recipient = self._require_user(user_id, recipient_username)
        created_at = int(time.time())
        with self._connect() as connection:
            if not self._is_contact(connection, user_id, recipient["id"]):
                raise MessagingError(403, "Add this person as a contact before messaging.")
            cursor = connection.execute(
                """
                INSERT INTO messages(sender_id, recipient_id, body, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, recipient["id"], body, created_at),
            )
            message_id = cursor.lastrowid
        message = {
            "id": message_id,
            "sender": self.username_for_id(user_id),
            "recipient": recipient["username"],
            "body": body,
            "created_at": created_at,
        }
        event = {"type": "message", "message": message}
        self.broadcast_user(user_id, event)
        self.broadcast_user(recipient["id"], event)
        return message

    def public_channels(self):
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT channels.id, channels.name, channels.created_at,
                       users.username AS created_by
                FROM public_channels AS channels
                LEFT JOIN users ON users.id = channels.created_by
                ORDER BY channels.name COLLATE NOCASE
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def create_public_channel(self, user_id, name):
        name = self._normalize_public_channel_name(name)
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO public_channels(name, created_by, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (name, user_id, int(time.time())),
                )
                channel_id = cursor.lastrowid
                row = connection.execute(
                    """
                    SELECT channels.id, channels.name, channels.created_at,
                           users.username AS created_by
                    FROM public_channels AS channels
                    JOIN users ON users.id = channels.created_by
                    WHERE channels.id = ?
                    """,
                    (channel_id,),
                ).fetchone()
        except sqlite3.IntegrityError:
            raise MessagingError(409, "A public channel with that name already exists.") from None
        channel = dict(row)
        self.broadcast_all({"type": "channel_created", "channel": channel})
        return channel

    def public_channel_messages(self, user_id, channel_id):
        if type(channel_id) is not int or channel_id < 1:
            raise MessagingError(400, "Choose a valid public channel.")
        with self._connect() as connection:
            channel = connection.execute(
                "SELECT id FROM public_channels WHERE id = ?", (channel_id,)
            ).fetchone()
            if not channel:
                raise MessagingError(404, "That public channel does not exist.")
            rows = connection.execute(
                """
                SELECT messages.id, users.username AS sender, messages.body, messages.created_at
                FROM public_messages AS messages
                JOIN users ON users.id = messages.sender_id
                WHERE messages.channel_id = ?
                ORDER BY messages.id DESC LIMIT 100
                """,
                (channel_id,),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def send_public_message(self, user_id, channel_id, body):
        if type(channel_id) is not int or channel_id < 1:
            raise MessagingError(400, "Choose a valid public channel.")
        if not isinstance(body, str):
            raise MessagingError(400, "Message text is required.")
        body = body.strip()
        if not body or len(body) > MAX_MESSAGE_LENGTH:
            raise MessagingError(400, "Messages must contain 1–4000 characters.")
        with self._connect() as connection:
            channel = connection.execute(
                "SELECT id FROM public_channels WHERE id = ?", (channel_id,)
            ).fetchone()
            if not channel:
                raise MessagingError(404, "That public channel does not exist.")
            cursor = connection.execute(
                """
                INSERT INTO public_messages(channel_id, sender_id, body, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (channel_id, user_id, body, int(time.time())),
            )
            row = connection.execute(
                """
                SELECT messages.id, users.username AS sender, messages.body,
                       messages.created_at
                FROM public_messages AS messages
                JOIN users ON users.id = messages.sender_id
                WHERE messages.id = ?
                """,
                (cursor.lastrowid,),
            ).fetchone()
        message = dict(row)
        event = {"type": "public_message", "channel_id": channel_id, "message": message}
        self.broadcast_all(event)
        return message

    def online_user_ids(self):
        with self._clients_lock:
            return {user_id for user_id, clients in self._clients.items() if clients}

    def broadcast_user(self, user_id, payload):
        with self._clients_lock:
            clients = list(self._clients.get(user_id, ()))
        for client in clients:
            try:
                self._send_websocket(client, payload)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self._remove_client(user_id, client)

    def broadcast_all(self, payload):
        with self._clients_lock:
            clients = [
                (user_id, client)
                for user_id, user_clients in self._clients.items()
                for client in user_clients
            ]
        for user_id, client in clients:
            try:
                self._send_websocket(client, payload)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self._remove_client(user_id, client)

    def broadcast_contacts(self, user_id, payload):
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT CASE WHEN requester_id = ? THEN recipient_id ELSE requester_id END AS contact_id
                FROM contact_requests
                WHERE status = 'accepted' AND (requester_id = ? OR recipient_id = ?)
                """,
                (user_id, user_id, user_id),
            ).fetchall()
        for row in rows:
            self.broadcast_user(row["contact_id"], payload)

    @staticmethod
    def _read_exact(handler, length):
        chunks = []
        remaining = length
        while remaining:
            chunk = handler.rfile.read(remaining)
            if not chunk:
                raise ConnectionError("WebSocket connection closed.")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @classmethod
    def _read_websocket_frame(cls, handler):
        first = handler.rfile.read(2)
        if not first:
            return None
        if len(first) != 2:
            raise ConnectionError("Incomplete WebSocket frame.")
        fin = first[0] & 0x80
        opcode = first[0] & 0x0F
        masked = first[1] & 0x80
        length = first[1] & 0x7F
        if not fin or first[0] & 0x70 or not masked:
            raise ValueError("Unsupported WebSocket frame.")
        if length == 126:
            length = struct.unpack("!H", cls._read_exact(handler, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", cls._read_exact(handler, 8))[0]
        if length > MAX_WEBSOCKET_MESSAGE_LENGTH:
            raise ValueError("WebSocket message exceeds the size limit.")
        mask = cls._read_exact(handler, 4)
        payload = cls._read_exact(handler, length)
        return opcode, bytes(value ^ mask[index % 4] for index, value in enumerate(payload))

    @staticmethod
    def _send_websocket_frame(handler, payload, opcode=1):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        lock = getattr(handler, "_messaging_send_lock", None)
        if lock is None:
            lock = threading.Lock()
            handler._messaging_send_lock = lock
        with lock:
            handler.wfile.write(header + payload)
            handler.wfile.flush()

    def _send_websocket(self, handler, payload):
        self._send_websocket_frame(handler, json.dumps(payload, separators=(",", ":")))

    def _remove_client(self, user_id, handler):
        with self._clients_lock:
            clients = self._clients.get(user_id)
            if not clients:
                return
            clients.discard(handler)
            if not clients:
                self._clients.pop(user_id, None)

    def serve_websocket(self, handler, user):
        origin = handler.headers.get("Origin", "")
        host = handler.headers.get("Host", "")
        parsed_origin = urllib.parse.urlsplit(origin)
        expected_scheme = "https" if getattr(handler.server, "is_secure", False) else "http"
        if not host or parsed_origin.netloc.lower() != host.lower() or parsed_origin.scheme != expected_scheme:
            handler.send_error(403, "Invalid WebSocket origin.")
            return
        key = handler.headers.get("Sec-WebSocket-Key", "")
        try:
            decoded_key = base64.b64decode(key, validate=True)
        except (ValueError, TypeError):
            decoded_key = b""
        if (
            handler.headers.get("Upgrade", "").lower() != "websocket"
            or "upgrade" not in handler.headers.get("Connection", "").lower()
            or handler.headers.get("Sec-WebSocket-Version") != "13"
            or len(decoded_key) != 16
        ):
            handler.send_error(400, "Invalid WebSocket handshake.")
            return
        accept = base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode("ascii")).digest()).decode("ascii")
        handler._messaging_send_lock = threading.Lock()
        handler.send_response(101, "Switching Protocols")
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept)
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        user_id = user["id"]
        with self._clients_lock:
            self._clients.setdefault(user_id, set()).add(handler)
        self._send_websocket(handler, {"type": "ready", "username": user["username"]})
        self.broadcast_contacts(user_id, {"type": "presence", "username": user["username"], "online": True})
        try:
            while True:
                frame = self._read_websocket_frame(handler)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 8:
                    self._send_websocket_frame(handler, payload[:125], opcode=8)
                    break
                if opcode == 9:
                    self._send_websocket_frame(handler, payload, opcode=10)
                    continue
                if opcode != 1:
                    raise ValueError("Only text WebSocket messages are supported.")
                raise ValueError("Client WebSocket messages are not supported.")
        except (ConnectionError, BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            self._remove_client(user_id, handler)
            self.broadcast_contacts(user_id, {"type": "presence", "username": user["username"], "online": False})
