import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import Dict, List
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

DEFAULT_TARGET_URL = "https://www.pokemoncenter.com/category/trading-card-game"
DEFAULT_POLL_INTERVAL_SECONDS = 90
DEFAULT_MONITOR_DURATION_HOURS = 24
REQUEST_TIMEOUT = 20
HOST = "0.0.0.0"
PORT = 8000
ROOT = Path(__file__).parent


@dataclass
class MonitorConfig:
    target_url: str = DEFAULT_TARGET_URL
    poll_interval_seconds: int = DEFAULT_POLL_INTERVAL_SECONDS
    duration_hours: int = DEFAULT_MONITOR_DURATION_HOURS
    started_at: str | None = None
    ends_at: str | None = None
    active: bool = False


@dataclass
class MonitorState:
    products: Dict[str, dict] = field(default_factory=dict)
    new_products: List[dict] = field(default_factory=list)
    last_checked: str | None = None
    last_error: str | None = None
    config: MonitorConfig = field(default_factory=MonitorConfig)


class ProductLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.products: Dict[str, dict] = {}
        self.capture = False
        self.current_href = ""
        self.current_text: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attr_map = dict(attrs)
        href = attr_map.get("href", "")
        if "/product/" in href:
            self.capture = True
            self.current_href = href
            self.current_text = []

    def handle_data(self, data):
        if self.capture:
            stripped = data.strip()
            if stripped:
                self.current_text.append(stripped)

    def handle_endtag(self, tag):
        if tag != "a" or not self.capture:
            return
        title = " ".join(self.current_text).strip()
        if title:
            full_url = urljoin(state.config.target_url, self.current_href)
            product_id = full_url.split("?")[0]
            self.products[product_id] = {
                "id": product_id,
                "title": title,
                "url": full_url,
            }
        self.capture = False
        self.current_href = ""
        self.current_text = []


state = MonitorState()
state_lock = threading.Lock()
subscribers: List[Queue] = []
subscribers_lock = threading.Lock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def notify_subscribers(event: dict) -> None:
    with subscribers_lock:
        stale = []
        for q in subscribers:
            try:
                q.put_nowait(event)
            except Exception:
                stale.append(q)
        for q in stale:
            if q in subscribers:
                subscribers.remove(q)


def valid_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def scrape_products(url: str) -> List[dict]:
    request = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        },
    )
    with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        html = response.read().decode("utf-8", errors="ignore")

    parser = ProductLinkParser()
    parser.feed(html)
    return list(parser.products.values())


def reset_monitor(config: MonitorConfig) -> None:
    state.products = {}
    state.new_products = []
    state.last_error = None
    state.last_checked = None
    state.config = config


def monitor_loop() -> None:
    while True:
        with state_lock:
            config = state.config

        if not config.active:
            time.sleep(1)
            continue

        if config.ends_at and datetime.fromisoformat(config.ends_at) < datetime.now(timezone.utc):
            with state_lock:
                state.config.active = False
            notify_subscribers({"type": "stopped", "detected_at": now(), "reason": "监控时长已到"})
            time.sleep(1)
            continue

        try:
            latest_products = scrape_products(config.target_url)
            current_map = {item["id"]: item for item in latest_products}
            with state_lock:
                old_ids = set(state.products.keys())
                detected = [current_map[pid] for pid in current_map.keys() if pid not in old_ids]
                if detected:
                    state.new_products = detected + state.new_products
                    notify_subscribers(
                        {
                            "type": "new_products",
                            "detected_at": now(),
                            "products": detected,
                        }
                    )

                state.products = current_map
                state.last_checked = now()
                state.last_error = None
        except Exception as exc:  # noqa: BLE001
            with state_lock:
                state.last_checked = now()
                state.last_error = str(exc)
            notify_subscribers({"type": "error", "detected_at": now(), "message": str(exc)})

        time.sleep(max(5, config.poll_interval_seconds))


class Handler(BaseHTTPRequestHandler):
    def _write(self, content: bytes, content_type: str, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        return json.loads(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/":
            html = read_text(ROOT / "templates/index.html")
            self._write(html.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path == "/static/style.css":
            self._write(read_text(ROOT / "static/style.css").encode("utf-8"), "text/css")
            return

        if path == "/static/app.js":
            self._write(
                read_text(ROOT / "static/app.js").encode("utf-8"),
                "application/javascript; charset=utf-8",
            )
            return

        if path == "/api/status":
            with state_lock:
                payload = {
                    "total_products": len(state.products),
                    "last_checked": state.last_checked,
                    "last_error": state.last_error,
                    "new_products": state.new_products[:20],
                    "config": {
                        "target_url": state.config.target_url,
                        "poll_interval_seconds": state.config.poll_interval_seconds,
                        "duration_hours": state.config.duration_hours,
                        "started_at": state.config.started_at,
                        "ends_at": state.config.ends_at,
                        "active": state.config.active,
                    },
                }
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._write(body, "application/json; charset=utf-8")
            return

        if path == "/events":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            q: Queue = Queue()
            with subscribers_lock:
                subscribers.append(q)

            try:
                while True:
                    try:
                        event = q.get(timeout=25)
                        self.wfile.write(
                            f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                        )
                    except Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                with subscribers_lock:
                    if q in subscribers:
                        subscribers.remove(q)
            return

        self._write(b"Not Found", "text/plain", code=404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/config":
            self._write(b"Not Found", "text/plain", code=404)
            return

        try:
            payload = self._read_json_body()
            target_url = str(payload.get("target_url", "")).strip()
            poll_interval_seconds = int(payload.get("poll_interval_seconds", DEFAULT_POLL_INTERVAL_SECONDS))
            duration_hours = int(payload.get("duration_hours", DEFAULT_MONITOR_DURATION_HOURS))

            if not valid_http_url(target_url):
                raise ValueError("请输入合法的 http/https 网址")
            if poll_interval_seconds < 5 or poll_interval_seconds > 3600:
                raise ValueError("刷新周期必须在 5~3600 秒")
            if duration_hours < 1 or duration_hours > 24 * 30:
                raise ValueError("监控时长必须在 1~720 小时")

            start_time = datetime.now(timezone.utc)
            config = MonitorConfig(
                target_url=target_url,
                poll_interval_seconds=poll_interval_seconds,
                duration_hours=duration_hours,
                started_at=start_time.isoformat(),
                ends_at=(start_time + timedelta(hours=duration_hours)).isoformat(),
                active=True,
            )

            with state_lock:
                reset_monitor(config)

            notify_subscribers({"type": "reconfigured", "detected_at": now()})
            body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self._write(body, "application/json; charset=utf-8")
        except Exception as exc:  # noqa: BLE001
            body = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
            self._write(body, "application/json; charset=utf-8", code=400)


if __name__ == "__main__":
    with state_lock:
        reset_monitor(
            MonitorConfig(
                target_url=DEFAULT_TARGET_URL,
                poll_interval_seconds=DEFAULT_POLL_INTERVAL_SECONDS,
                duration_hours=DEFAULT_MONITOR_DURATION_HOURS,
                started_at=now(),
                ends_at=(datetime.now(timezone.utc) + timedelta(hours=DEFAULT_MONITOR_DURATION_HOURS)).isoformat(),
                active=True,
            )
        )

    bootstrap = threading.Thread(target=monitor_loop, daemon=True)
    bootstrap.start()

    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Server running at http://127.0.0.1:{PORT}")
    server.serve_forever()
