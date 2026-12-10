import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from messaging_service import MessagingError, MessagingService

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "4173"))
ROOT = Path(__file__).parent.resolve()
TLS_CERT_FILE = os.environ.get("TLS_CERT_FILE", "").strip()
TLS_KEY_FILE = os.environ.get("TLS_KEY_FILE", "").strip()
MESSAGING_DB_PATH = os.environ.get(
    "MESSAGING_DB_PATH",
    str(Path.home() / ".dolphinssuck" / "messages.sqlite3"),
)
messaging_service = MessagingService(MESSAGING_DB_PATH)
PUBLIC_AI_BASE_URL = "https://text.pollinations.ai/openai"
MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 5_000_000
MODEL_CACHE_SECONDS = 60
CATALOG_CACHE_SECONDS = 3600
model_cache = {"expires": 0, "models": []}
model_cache_lock = threading.Lock()
SERAPH_REPOSITORY_URL = "https://raw.githubusercontent.com/a456pur/seraph/main"
seraph_catalog_cache = {"expires": 0, "games": []}
SELENITE_REPOSITORY_URL = "https://raw.githubusercontent.com/selenite-cc/selenite-old/main"
SELENITE_PAGES_URL = "https://selenite-cc.github.io/selenite-old"
selenite_catalog_cache = {"expires": 0, "games": []}
GN_MATH_ASSETS_URL = "https://raw.githubusercontent.com/gn-math/assets/main"
GN_MATH_COVERS_URL = "https://raw.githubusercontent.com/gn-math/covers/main"
GN_MATH_PAGES_URL = "https://gn-math.github.io/html"
gn_math_catalog_cache = {"expires": 0, "games": []}
VENDOR_ASSET_ROOTS = {
    "/vendor/scramjet/": ROOT / "node_modules" / "@mercuryworkshop" / "scramjet" / "dist",
    "/vendor/controller/": ROOT / "node_modules" / "@mercuryworkshop" / "scramjet-controller" / "dist",
    "/vendor/epoxy/": ROOT / "node_modules" / "@mercuryworkshop" / "epoxy-transport" / "dist",
}


class ConfigurationError(Exception):
    pass


class ProviderError(Exception):
    pass


def node_binary():
    configured = os.environ.get("NODE_BINARY", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate)
        raise RuntimeError("NODE_BINARY does not point to an executable Node.js binary.")

    system_node = shutil.which("node")
    if system_node:
        return system_node

    local_node = Path.home() / ".cache" / "dolphinssuck" / "node-v24.23.0-darwin-arm64" / "bin" / "node"
    if local_node.is_file():
        return str(local_node)
    raise RuntimeError("Scramjet needs Node.js. Install Node.js or set NODE_BINARY.")


def start_wisp_server():
    if not (ROOT / "node_modules" / "@mercuryworkshop" / "wisp-js").is_dir():
        raise RuntimeError("Scramjet dependencies are missing. Run npm install before starting the site.")

    try:
        wisp_port = int(os.environ.get("WISP_PORT", "5001"))
    except ValueError:
        raise RuntimeError("WISP_PORT must be a valid TCP port.") from None
    if not 1 <= wisp_port <= 65535:
        raise RuntimeError("WISP_PORT must be a valid TCP port.")

    process = subprocess.Popen(
        [node_binary(), str(ROOT / "wisp-server.mjs")],
        cwd=str(ROOT),
        env=os.environ.copy(),
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("The Scramjet Wisp transport exited before it became ready.")
        try:
            with socket.create_connection(("127.0.0.1", wisp_port), timeout=0.1):
                return process
        except OSError:
            time.sleep(0.05)

    process.terminate()
    process.wait(timeout=2)
    raise RuntimeError("The Scramjet Wisp transport did not start within five seconds.")


def api_base_url():
    raw_url = os.environ.get("AI_BASE_URL", "").strip() or PUBLIC_AI_BASE_URL
    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigurationError("Set AI_BASE_URL to your OpenAI-compatible API base URL.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigurationError("AI_BASE_URL must not contain credentials, a query, or a fragment.")
    return raw_url.rstrip("/")


def api_headers():
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    api_key = os.environ.get("AI_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    return headers


def provider_http_error(error):
    body_text = error.read(2048).decode("utf-8", errors="replace")
    message = body_text
    try:
        error_payload = json.loads(body_text)
        provider_error = error_payload.get("error")
        if isinstance(provider_error, dict):
            message = provider_error.get("message", body_text)
        elif isinstance(provider_error, str):
            message = provider_error
    except (json.JSONDecodeError, AttributeError):
        pass
    return f"The model provider returned HTTP {error.code}: {str(message)[:500]}"


def provider_request(path, payload=None):
    url = api_base_url() + "/" + path.lstrip("/")
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=api_headers(), method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=120 if body is not None else 20) as response:
            response_body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(response_body) > MAX_RESPONSE_BYTES:
                raise ProviderError("The provider response exceeded the size limit.")
            return json.loads(response_body.decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise ProviderError(provider_http_error(error)) from None
    except urllib.error.URLError as error:
        raise ProviderError(f"Could not reach the configured model provider: {error.reason}") from None
    except TimeoutError:
        raise ProviderError("The model provider timed out while processing the request.") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError("The model provider returned an invalid JSON response.") from None


def open_chat_stream(model_id, messages):
    url = api_base_url() + "/chat/completions"
    payload = {"model": model_id, "messages": messages, "stream": True}
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**api_headers(), "Accept": "text/event-stream, application/json"},
        method="POST",
    )
    try:
        return urllib.request.urlopen(request, timeout=120)
    except urllib.error.HTTPError as error:
        raise ProviderError(provider_http_error(error)) from None
    except urllib.error.URLError as error:
        raise ProviderError(f"Could not reach the configured model provider: {error.reason}") from None
    except TimeoutError:
        raise ProviderError("The model provider timed out while processing the request.") from None


def stream_event_delta(event_data):
    if event_data == "[DONE]":
        return "", True
    try:
        payload = json.loads(event_data)
    except json.JSONDecodeError:
        raise ProviderError("The model provider returned an invalid streaming event.") from None
    if not isinstance(payload, dict):
        return "", False
    if "error" in payload:
        error = payload["error"]
        if isinstance(error, dict):
            error = error.get("message", error)
        raise ProviderError(f"The model provider returned an error: {str(error)[:500]}")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return "", False
    choice = choices[0]
    delta = choice.get("delta")
    content = delta.get("content") if isinstance(delta, dict) else None
    if content is None:
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content, False
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "".join(parts), False
    return "", False


def provider_stream_deltas(response):
    if response.headers.get_content_type() != "text/event-stream":
        response_body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(response_body) > MAX_RESPONSE_BYTES:
            raise ProviderError("The provider response exceeded the size limit.")
        try:
            payload = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProviderError("The model provider returned an invalid JSON response.") from None
        if isinstance(payload, dict) and "error" in payload:
            error = payload["error"]
            if isinstance(error, dict):
                error = error.get("message", error)
            raise ProviderError(f"The model provider returned an error: {str(error)[:500]}")
        yield assistant_text(payload)
        return

    total_bytes = 0
    event_data = []
    for raw_line in response:
        total_bytes += len(raw_line)
        if total_bytes > MAX_RESPONSE_BYTES:
            raise ProviderError("The provider response exceeded the size limit.")
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            raise ProviderError("The model provider returned an invalid streaming event.") from None
        if line in ("\n", "\r\n"):
            if event_data:
                delta, finished = stream_event_delta("\n".join(event_data))
                event_data.clear()
                if delta:
                    yield delta
                if finished:
                    return
        elif line.startswith("data:"):
            event_data.append(line[5:].strip())

    if event_data:
        delta, _ = stream_event_delta("\n".join(event_data))
        if delta:
            yield delta


def available_models():
    configured = [item.strip() for item in os.environ.get("AI_MODELS", "").split(",") if item.strip()]
    if configured:
        return [{"id": model_id, "name": model_id} for model_id in configured]

    now = time.monotonic()
    with model_cache_lock:
        if model_cache["expires"] > now:
            return model_cache["models"]
        response = provider_request("models")
        entries = response.get("data") if isinstance(response, dict) else None
        if not isinstance(entries, list):
            raise ProviderError("The model provider's /models response must contain a data list.")
        models = []
        seen = set()
        for entry in entries:
            model_id = entry.get("id") if isinstance(entry, dict) else None
            if isinstance(model_id, str) and model_id and model_id not in seen:
                model_name = "GPT-6 Luna — free public model" if model_id == "openai-fast" else model_id
                models.append({"id": model_id, "name": model_name})
                seen.add(model_id)
        if not models:
            raise ProviderError("The model provider returned no available models.")
        model_cache["models"] = models
        model_cache["expires"] = now + MODEL_CACHE_SECONDS
        return models


def assistant_text(response):
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ProviderError("The model provider returned no assistant message.") from None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        if parts:
            return "\n".join(parts)
    raise ProviderError("The model provider returned an unsupported assistant message format.")


def is_removed_game(name, *identifiers):
    values = " ".join(str(value) for value in (name, *identifiers) if value)
    return re.search(r"umineko", values, re.I) is not None


def seraph_catalog():
    now = time.monotonic()
    if seraph_catalog_cache["expires"] > now and seraph_catalog_cache["games"]:
        return seraph_catalog_cache["games"]
    request = urllib.request.Request(
        SERAPH_REPOSITORY_URL + "/games/index.html",
        headers={"User-Agent": "MucinexLearning/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        page = response.read(MAX_RESPONSE_BYTES + 1).decode("utf-8", errors="replace")
    if len(page.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ProviderError("The Seraph catalog exceeded the response limit.")

    games = []
    seen = set()
    anchor_pattern = re.compile(
        r'<a\b[^>]*href=["\']([^"\']+?/index\.html)["\'][^>]*>(.*?)</a>',
        re.I | re.S,
    )
    for href, body in anchor_pattern.findall(page):
        name_match = re.search(r'<h2[^>]*>(.*?)</h2>', body, re.I | re.S)
        name = re.sub(r"<[^>]+>", "", name_match.group(1) if name_match else "").strip()
        name = re.sub(r"\s+", " ", name)
        cover_match = re.search(r"url\(['\"]?([^'\"\)]+)", body, re.I)
        genre_match = re.search(r'data-genre=["\']([^"\']+)', body, re.I)
        if not name:
            continue
        folder = href.split("/index.html", 1)[0].strip("/")
        if not folder or folder in seen:
            continue
        if is_removed_game(name, folder):
            continue
        seen.add(folder)
        cover = cover_match.group(1).strip() if cover_match else ""
        if cover.startswith("../"):
            cover = "/images/thumbnails/" + cover.rsplit("/thumbnails/", 1)[-1] if "/thumbnails/" in cover else cover
        games.append({"name": name, "folder": folder, "cover": cover, "genre": genre_match.group(1).lower() if genre_match else "other"})

    games.sort(key=lambda game: game["name"].lower())
    seraph_catalog_cache["games"] = games
    seraph_catalog_cache["expires"] = now + CATALOG_CACHE_SECONDS
    return games


def selenite_catalog():
    now = time.monotonic()
    if selenite_catalog_cache["expires"] > now and selenite_catalog_cache["games"]:
        return selenite_catalog_cache["games"]
    request = urllib.request.Request(
        SELENITE_REPOSITORY_URL + "/games.json",
        headers={"User-Agent": "MucinexLearning/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.URLError as error:
        raise ProviderError(f"Could not reach the Selenite game catalog: {error.reason}") from None
    except TimeoutError:
        raise ProviderError("The Selenite game catalog request timed out.") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderError("The Selenite game catalog exceeded the response limit.")
    try:
        entries = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError("The Selenite game catalog returned invalid JSON.") from None
    if not isinstance(entries, list):
        raise ProviderError("The Selenite game catalog must contain a list of games.")

    games = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        directory = entry.get("directory")
        image = entry.get("image")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(directory, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]+", directory)
            or directory in seen
            or not isinstance(image, str)
            or not image
            or image.startswith("/")
            or "\\" in image
            or any(part in ("", ".", "..") for part in image.split("/"))
            or any(ord(char) < 32 for char in image)
        ):
            continue
        if is_removed_game(name, directory):
            continue
        seen.add(directory)
        encoded_directory = urllib.parse.quote(directory, safe="._-")
        encoded_image = "/".join(urllib.parse.quote(part, safe="._-") for part in image.split("/"))
        base_url = f"{SELENITE_PAGES_URL}/{encoded_directory}"
        games.append({
            "name": name.strip(),
            "id": directory,
            "directory": directory,
            "cover": f"{base_url}/{encoded_image}",
            "url": f"{base_url}/index.html",
            "provider": "selenite",
        })

    games.sort(key=lambda game: game["name"].casefold())
    selenite_catalog_cache["games"] = games
    selenite_catalog_cache["expires"] = now + CATALOG_CACHE_SECONDS
    return games


def gn_math_catalog():
    now = time.monotonic()
    if gn_math_catalog_cache["expires"] > now and gn_math_catalog_cache["games"]:
        return gn_math_catalog_cache["games"]
    request = urllib.request.Request(
        GN_MATH_ASSETS_URL + "/zones.json",
        headers={"User-Agent": "MucinexLearning/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.URLError as error:
        raise ProviderError(f"Could not reach the GN-Math game catalog: {error.reason}") from None
    except TimeoutError:
        raise ProviderError("The GN-Math game catalog request timed out.") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderError("The GN-Math game catalog exceeded the response limit.")
    try:
        entries = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError("The GN-Math game catalog returned invalid JSON.") from None
    if not isinstance(entries, list):
        raise ProviderError("The GN-Math game catalog must contain a list of games.")

    games = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        game_id = entry.get("id")
        name = entry.get("name")
        game_path = entry.get("url")
        cover_path = entry.get("cover")
        if (
            type(game_id) is not int
            or game_id < 0
            or game_id in seen
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(game_path, str)
            or not game_path.startswith("{HTML_URL}/")
            or not re.fullmatch(r"[A-Za-z0-9._-]+\.html(?:-a)?", game_path.removeprefix("{HTML_URL}/"))
            or not isinstance(cover_path, str)
            or not cover_path.startswith("{COVER_URL}/")
        ):
            continue
        cover_file = cover_path.removeprefix("{COVER_URL}/")
        if not re.fullmatch(r"[0-9]+(?:-[A-Za-z0-9]+)?\.(?:png|gif)", cover_file):
            continue
        game_file = game_path.removeprefix("{HTML_URL}/")
        if is_removed_game(name, game_id, game_file):
            continue
        seen.add(game_id)
        games.append({
            "id": str(game_id),
            "name": name.strip(),
            "cover": GN_MATH_COVERS_URL + "/" + urllib.parse.quote(cover_file, safe=".-"),
            "url": f"{GN_MATH_PAGES_URL}/{urllib.parse.quote(game_file, safe='.-')}",
            "provider": "gn-math",
        })

    games.sort(key=lambda game: game["name"].casefold())
    gn_math_catalog_cache["games"] = games
    gn_math_catalog_cache["expires"] = now + CATALOG_CACHE_SECONDS
    return games


class RequestHandler(BaseHTTPRequestHandler):
    def serve_local_file(self, file_path, content_type=None, cache_control="no-store", include_body=True):
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def serve_vendor_asset(self, url_path):
        for prefix, asset_root in VENDOR_ASSET_ROOTS.items():
            if not url_path.startswith(prefix):
                continue
            relative_path = urllib.parse.unquote(url_path[len(prefix):])
            if (
                not relative_path
                or not re.fullmatch(r"[A-Za-z0-9._/-]+", relative_path)
                or any(part in ("", ".", "..") for part in relative_path.split("/"))
            ):
                self.send_error(404)
                return True
            asset_root = asset_root.resolve()
            file_path = (asset_root / relative_path).resolve()
            if not file_path.is_relative_to(asset_root) or not file_path.is_file():
                self.send_error(404)
                return True
            content_type = "application/wasm" if file_path.suffix == ".wasm" else None
            self.serve_local_file(file_path, content_type, "public, max-age=3600")
            return True
        return False

    def send_json(self, status, payload, cache_control="no-store", extra_headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def require_messaging_origin(self):
        origin = self.headers.get("Origin", "")
        parsed_origin = urllib.parse.urlsplit(origin)
        expected_scheme = "https" if getattr(self.server, "is_secure", False) else "http"
        host = self.headers.get("Host", "")
        if (
            not host
            or parsed_origin.scheme != expected_scheme
            or parsed_origin.netloc.lower() != host.lower()
            or parsed_origin.path
            or parsed_origin.query
            or parsed_origin.fragment
        ):
            raise MessagingError(403, "The request origin could not be verified.")

    def messaging_json_body(self):
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            raise MessagingError(415, "Send this request as application/json.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise MessagingError(400, "The request has an invalid Content-Length.") from None
        if length <= 0 or length > 32_000:
            raise MessagingError(413, "The request is empty or exceeds the size limit.")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MessagingError(400, "The request must contain valid JSON.") from None
        if not isinstance(payload, dict):
            raise MessagingError(400, "The request must contain a JSON object.")
        return payload

    def messaging_user(self):
        user = messaging_service.user_for_cookie(self.headers.get("Cookie"))
        if not user:
            raise MessagingError(401, "Sign in to use messages and calls.")
        return user

    def serve_messaging_get(self, path):
        try:
            user = self.messaging_user()
            if path == "/api/messaging/me":
                self.send_json(200, {"user": user})
                return
            if path == "/api/messaging/contacts":
                self.send_json(200, messaging_service.contacts(user["id"]))
                return
            if path == "/api/messaging/messages":
                username = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("with", [""])[0]
                self.send_json(200, {"messages": messaging_service.messages(user["id"], username)})
                return
            if path == "/api/messaging/channels":
                self.send_json(200, {"channels": messaging_service.public_channels()})
                return
            if path == "/api/messaging/channel-messages":
                raw_channel_id = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("channel_id", [""])[0]
                try:
                    channel_id = int(raw_channel_id)
                except ValueError:
                    channel_id = 0
                self.send_json(
                    200,
                    {"messages": messaging_service.public_channel_messages(user["id"], channel_id)},
                )
                return
            self.send_json(404, {"error": "Messaging endpoint not found."})
        except MessagingError as error:
            self.send_json(error.status, {"error": error.message})

    def serve_messaging_post(self, path):
        try:
            self.require_messaging_origin()
            payload = self.messaging_json_body()
            remote_address = self.client_address[0]
            secure = getattr(self.server, "is_secure", False)
            if path == "/api/messaging/register":
                user, token = messaging_service.register(payload.get("username"), payload.get("password"), remote_address)
                self.send_json(
                    201,
                    {"user": user},
                    extra_headers={"Set-Cookie": messaging_service.session_cookie(token, secure)},
                )
                return
            if path == "/api/messaging/login":
                user, token = messaging_service.login(payload.get("username"), payload.get("password"), remote_address)
                self.send_json(
                    200,
                    {"user": user},
                    extra_headers={"Set-Cookie": messaging_service.session_cookie(token, secure)},
                )
                return
            if path == "/api/messaging/logout":
                self.messaging_user()
                messaging_service.logout(self.headers.get("Cookie"))
                self.send_json(
                    200,
                    {"ok": True},
                    extra_headers={"Set-Cookie": messaging_service.clear_session_cookie(secure)},
                )
                return
            user = self.messaging_user()
            if path == "/api/messaging/contacts/request":
                result = messaging_service.request_contact(user["id"], payload.get("username"))
                self.send_json(201, result)
                return
            if path == "/api/messaging/contacts/respond":
                accepted = payload.get("accepted")
                if not isinstance(accepted, bool):
                    raise MessagingError(400, "Choose whether to accept the contact request.")
                result = messaging_service.respond_contact(user["id"], payload.get("username"), accepted)
                self.send_json(200, result)
                return
            if path == "/api/messaging/messages":
                result = messaging_service.send_message(user["id"], payload.get("to"), payload.get("body"))
                self.send_json(201, {"message": result})
                return
            if path == "/api/messaging/channels":
                result = messaging_service.create_public_channel(user["id"], payload.get("name"))
                self.send_json(201, {"channel": result})
                return
            if path == "/api/messaging/channel-messages":
                result = messaging_service.send_public_message(
                    user["id"], payload.get("channel_id"), payload.get("body")
                )
                self.send_json(201, {"message": result})
                return
            self.send_json(404, {"error": "Messaging endpoint not found."})
        except MessagingError as error:
            self.send_json(error.status, {"error": error.message})

    def send_chat_event(self, payload):
        body = ("data: " + json.dumps(payload) + "\n\n").encode("utf-8")
        self.wfile.write(body)
        self.wfile.flush()

    def serve_favicon(self, include_body=True):
        body = Path(__file__).with_name("favicon.svg").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/svg+xml")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def serve_seraph_asset(self, url_path, include_body=True):
        decoded_path = urllib.parse.unquote(url_path)
        relative_path = decoded_path.removeprefix("/seraph/game/")
        if relative_path == "":
            self.send_error(404)
            return
        if not re.fullmatch(r"[A-Za-z0-9_.\-/]+", relative_path):
            self.send_error(404)
            return
        upstream_url = SERAPH_REPOSITORY_URL + "/games/" + relative_path
        upstream_headers = {"User-Agent": "MucinexLearning/1.0"}
        if self.headers.get("Range"):
            upstream_headers["Range"] = self.headers["Range"]
        request = urllib.request.Request(upstream_url, headers=upstream_headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                content_type = mimetypes.guess_type(relative_path)[0] or "application/octet-stream"
                content_length = response.headers.get("Content-Length")
                upstream_status = response.status
                self.send_response(upstream_status)
                self.send_header("Content-Type", content_type)
                if content_length:
                    self.send_header("Content-Length", content_length)
                self.send_header("Accept-Ranges", "bytes")
                if relative_path.lower().endswith(".html"):
                    self.send_header("Cache-Control", "public, max-age=300")
                else:
                    self.send_header("Cache-Control", "public, max-age=3600")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("X-Content-Type-Options", "nosniff")
                if response.headers.get("Content-Range"):
                    self.send_header("Content-Range", response.headers["Content-Range"])
                self.end_headers()
                if include_body:
                    while True:
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
        except urllib.error.HTTPError as error:
            self.send_error(error.code)
            return
        except (urllib.error.URLError, TimeoutError):
            self.send_error(502)
            return

    def serve_seraph_cover(self, url_path, include_body=True):
        decoded_path = urllib.parse.unquote(url_path)
        relative_path = decoded_path.removeprefix("/seraph/cover/")
        if not re.fullmatch(r"[A-Za-z0-9_.\-/]+", relative_path):
            self.send_error(404)
            return
        upstream_url = SERAPH_REPOSITORY_URL + "/" + relative_path
        request = urllib.request.Request(upstream_url, headers={"User-Agent": "MucinexLearning/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                content_type = response.headers.get("Content-Type") or mimetypes.guess_type(relative_path)[0] or "application/octet-stream"
        except urllib.error.HTTPError as error:
            self.send_error(error.code)
            return
        except (urllib.error.URLError, TimeoutError):
            self.send_error(502)
            return
        if len(body) > MAX_RESPONSE_BYTES:
            self.send_error(413)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def serve_gn_math_cover(self, url_path, include_body=True):
        cover_file = urllib.parse.unquote(url_path.removeprefix("/gn-math/cover/"))
        if not re.fullmatch(r"[0-9]+(?:-[A-Za-z0-9]+)?\.(?:png|gif)", cover_file):
            self.send_error(404)
            return
        request = urllib.request.Request(
            GN_MATH_COVERS_URL + "/" + urllib.parse.quote(cover_file, safe=".-"),
            headers={"User-Agent": "MucinexLearning/1.0"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            self.send_error(error.code)
            return
        except (urllib.error.URLError, TimeoutError):
            self.send_error(502)
            return
        if len(body) > MAX_RESPONSE_BYTES:
            self.send_error(413)
            return
        content_type = "image/gif" if cover_file.endswith(".gif") else "image/png"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/messaging-client.js":
            self.serve_local_file(ROOT / "messaging-client.js", "text/javascript; charset=utf-8")
            return
        if path == "/api/messaging/socket":
            user = messaging_service.user_for_cookie(self.headers.get("Cookie"))
            if not user:
                self.send_error(401, "Sign in to use live messaging.")
                return
            messaging_service.serve_websocket(self, user)
            return
        if path in (
            "/api/messaging/me",
            "/api/messaging/contacts",
            "/api/messaging/messages",
            "/api/messaging/channels",
            "/api/messaging/channel-messages",
        ):
            self.serve_messaging_get(path)
            return
        if path == "/sw.js":
            self.serve_local_file(ROOT / "sw.js", "text/javascript; charset=utf-8")
            return
        if path == "/scramjet-browser.js":
            self.serve_local_file(ROOT / "scramjet-browser.js", "text/javascript; charset=utf-8")
            return
        if self.serve_vendor_asset(path):
            return
        if path == "/favicon.svg":
            self.serve_favicon()
            return
        if path == "/api/seraph/catalog":
            try:
                self.send_json(200, {"games": seraph_catalog()}, "public, max-age=300")
            except ProviderError as error:
                self.send_json(502, {"error": str(error)})
            except (urllib.error.URLError, TimeoutError):
                self.send_json(502, {"error": "Could not reach the Seraph catalog."})
            return
        if path == "/api/selenite/catalog":
            try:
                self.send_json(200, {"games": selenite_catalog()}, "public, max-age=300")
            except ProviderError as error:
                self.send_json(502, {"error": str(error)})
            return
        if path == "/api/gn-math/catalog":
            try:
                self.send_json(200, {"games": gn_math_catalog()}, "public, max-age=300")
            except ProviderError as error:
                self.send_json(502, {"error": str(error)})
            return
        if path == "/api/scramjet/config":
            self.send_json(200, {"wispUrl": "ws://127.0.0.1:%s/wisp/" % os.environ.get("WISP_PORT", "5001")})
            return
        if path.startswith("/gn-math/cover/"):
            self.serve_gn_math_cover(path)
            return
        if path == "/lumin-bridge.html":
            page = Path(__file__).with_name("lumin-bridge.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'; worker-src blob: https://a.luminsdk.com; script-src 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net; connect-src https:; img-src https: data: blob:; style-src 'unsafe-inline' https:; font-src https: data:; frame-src https://a.luminsdk.com https://drkesten.com https://milpagan.org https://catholicrebuttals.com https://instructure-ramen.hpsschools.org")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(page)
            return
        if path.startswith("/seraph/game/"):
            self.serve_seraph_asset(path)
            return
        if path.startswith("/seraph/cover/"):
            self.serve_seraph_cover(path)
            return
        if path == "/api/models":
            try:
                self.send_json(200, {"models": available_models()})
            except ConfigurationError as error:
                self.send_json(503, {"error": str(error)})
            except ProviderError as error:
                self.send_json(502, {"error": str(error)})
            return

        if path not in ("/", "/index.html"):
            self.send_error(404)
            return
        page = Path(__file__).with_name("index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(page)

    def do_HEAD(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/favicon.svg":
            self.serve_favicon(include_body=False)
            return
        self.send_error(404)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path.startswith("/api/messaging/"):
            self.serve_messaging_post(path)
            return
        if path != "/api/chat":
            self.send_error(404)
            return
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            self.send_json(415, {"error": "Send chat requests as application/json."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "The request has an invalid Content-Length."})
            return
        if length <= 0 or length > MAX_REQUEST_BYTES:
            self.send_json(413, {"error": "The chat request is empty or exceeds the size limit."})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(400, {"error": "The chat request must contain valid JSON."})
            return
        if not isinstance(payload, dict):
            self.send_json(400, {"error": "The chat request must be a JSON object."})
            return

        model_id = payload.get("model")
        messages = payload.get("messages")
        if not isinstance(model_id, str) or not model_id:
            self.send_json(400, {"error": "Choose a model before sending a message."})
            return
        if not isinstance(messages, list) or not messages or len(messages) > 50:
            self.send_json(400, {"error": "Include between 1 and 50 conversation messages."})
            return
        if any(
            not isinstance(message, dict)
            or message.get("role") not in ("user", "assistant")
            or not isinstance(message.get("content"), str)
            for message in messages
        ):
            self.send_json(400, {"error": "Messages must have user or assistant roles and text content."})
            return
        if sum(len(message["content"]) for message in messages) > 200_000:
            self.send_json(413, {"error": "The conversation exceeds the size limit."})
            return

        try:
            models = available_models()
            if model_id not in {model["id"] for model in models}:
                self.send_json(400, {"error": "That model is not available from the configured endpoint."})
                return
            provider_response = open_chat_stream(model_id, messages)
        except ConfigurationError as error:
            self.send_json(503, {"error": str(error)})
            return
        except ProviderError as error:
            self.send_json(502, {"error": str(error)})
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        try:
            with provider_response:
                received_text = False
                for delta in provider_stream_deltas(provider_response):
                    if delta:
                        received_text = True
                        self.send_chat_event({"delta": delta})
                if not received_text:
                    raise ProviderError("The model provider returned an empty reply.")
                self.send_chat_event({"done": True})
        except ProviderError as error:
            try:
                self.send_chat_event({"error": str(error)})
            except (BrokenPipeError, ConnectionResetError):
                pass
        except TimeoutError:
            try:
                self.send_chat_event({"error": "The model provider timed out while generating a reply."})
            except (BrokenPipeError, ConnectionResetError):
                pass
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format_string, *args):
        print("%s - %s" % (self.address_string(), format_string % args))


def tls_context():
    if bool(TLS_CERT_FILE) != bool(TLS_KEY_FILE):
        raise RuntimeError("Set both TLS_CERT_FILE and TLS_KEY_FILE to enable HTTPS.")
    loopback_hosts = {"127.0.0.1", "localhost", "::1"}
    if HOST not in loopback_hosts and not TLS_CERT_FILE:
        raise RuntimeError("Binding to a private network requires TLS_CERT_FILE and TLS_KEY_FILE.")
    if not TLS_CERT_FILE:
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(TLS_CERT_FILE, TLS_KEY_FILE)
    return context


if __name__ == "__main__":
    def handle_shutdown_signal(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_shutdown_signal)
    https_context = tls_context()
    wisp_process = start_wisp_server()
    try:
        server = ThreadingHTTPServer((HOST, PORT), RequestHandler)
        if https_context:
            server.socket = https_context.wrap_socket(server.socket, server_side=True)
        server.is_secure = https_context is not None
    except Exception:
        wisp_process.terminate()
        wisp_process.wait(timeout=2)
        raise
    protocol = "https" if server.is_secure else "http"
    print("Serving dolphinssuck at %s://%s:%s/" % (protocol, HOST, PORT))
    print("Scramjet Wisp transport listening on 127.0.0.1:%s." % os.environ.get("WISP_PORT", "5001"))
    if os.environ.get("AI_BASE_URL"):
        print("Using the configured OpenAI-compatible AI endpoint.")
    else:
        print("Using Pollinations' free, anonymous public text model.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dolphinssuck server.")
    finally:
        server.server_close()
        wisp_process.terminate()
        wisp_process.wait(timeout=2)
