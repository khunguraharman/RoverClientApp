"""Serve the local browser and relay media signaling and camera commands."""

import argparse
import json
import re
from functools import partial
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import uuid4


MAX_SDP_BYTES = 32 * 1024
LOCAL_PORT = 8090
DEFAULT_MEDIA_ADDRESS = "192.168.68.68:8081"
CAPTURE_DIRECTORY = Path(__file__).resolve().parent / "captures"
PHOTO_EXTENSIONS = {"image/jpeg": ".jpg", "image/x-nikon-nef": ".nef"}
CAPTURE_PATH = re.compile(r"/captures/(photo-[0-9a-f]{32}\.(jpg|nef))")
CAMERA_COMMANDS = {
    "/camera/capture": "/capture",
    "/camera/record/start": "/record/start",
    "/camera/record/stop": "/record/stop",
    "/camera/focus": "/focus",
}
TEXT = "text/plain; charset=utf-8"


class ReceiverHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, media, pi, page, **kwargs):
        self.media = media
        self.pi = pi
        self.page = page
        super().__init__(*args, **kwargs)

    def respond(self, status, content_type, body=b""):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.respond(200, "text/html; charset=utf-8", self.page)
        elif match := CAPTURE_PATH.fullmatch(self.path):
            if not self.local_host():
                self.send_error(403)
                return
            self.serve_capture(*match.groups())
        else:
            self.send_error(404)

    def local_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{LOCAL_PORT}", f"localhost:{LOCAL_PORT}")

    def serve_capture(self, filename, extension):
        try:
            photo = (CAPTURE_DIRECTORY / filename).open("rb")
        except OSError:
            self.send_error(404)
            return
        with photo:
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg" if extension == "jpg" else "image/x-nikon-nef")
            self.send_header("Content-Length", str(photo.seek(0, 2)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            photo.seek(0)
            copyfileobj(photo, self.wfile, length=64 * 1024)

    def do_POST(self):
        if not self.local_host():
            self.send_error(403)
        elif self.path == "/offer":
            self.relay_offer()
        elif self.path in CAMERA_COMMANDS:
            self.relay_command(CAMERA_COMMANDS[self.path])
        else:
            self.send_error(404)

    def relay_offer(self):
        if self.headers.get_content_type() != "application/sdp":
            self.send_error(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return
        if size < 1 or size > MAX_SDP_BYTES:
            self.send_error(413 if size > MAX_SDP_BYTES else 400)
            return

        offer = self.rfile.read(size)
        if len(offer) != size:
            self.send_error(400)
            return

        connection = HTTPConnection(*self.media, timeout=7)
        try:
            connection.request("POST", "/offer", offer, {"Content-Type": "application/sdp"})
            answer = connection.getresponse()
            if answer.status == 200:
                body = answer.read(MAX_SDP_BYTES + 1)
                if not body or len(body) > MAX_SDP_BYTES:
                    raise ValueError("invalid SDP response size")
                if answer.headers.get_content_type() != "application/sdp":
                    raise ValueError("expected an SDP response")
        except (OSError, HTTPException, ValueError):
            self.respond(502, TEXT, b"The configured media endpoint did not return a usable response.")
            return
        finally:
            connection.close()

        if answer.status == 200:
            self.respond(200, "application/sdp", body)
        elif answer.status == 404:
            self.respond(404, TEXT, b"The media endpoint does not expose POST /offer.")
        else:
            self.respond(502, TEXT, f"The media endpoint returned HTTP {answer.status}.".encode())

    def save_capture(self, response):
        extension = PHOTO_EXTENSIONS.get(response.headers.get_content_type())
        if extension is None or response.length is None or response.length <= 0:
            raise HTTPException("Expected a JPEG or Nikon NEF photo with a content length.")

        destination = CAPTURE_DIRECTORY / f"photo-{uuid4().hex}{extension}"
        CAPTURE_DIRECTORY.mkdir(exist_ok=True)
        with NamedTemporaryFile(dir=CAPTURE_DIRECTORY, delete=False) as photo:
            temporary = Path(photo.name)
            try:
                remaining = response.length
                while remaining:
                    chunk = response.read(min(remaining, 64 * 1024))
                    if not chunk:
                        raise HTTPException("The photo transfer ended early.")
                    photo.write(chunk)
                    remaining -= len(chunk)
                photo.close()
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
        return destination

    def relay_command(self, path):
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return
        if self.headers.get("Content-Length") != "2" or self.rfile.read(2) != b"{}":
            self.send_error(400)
            return

        connection = HTTPConnection(*self.pi, timeout=7)
        try:
            connection.request("POST", path, b"{}", {"Content-Type": "application/json"})
            response = connection.getresponse()
            status = response.status
            if path == "/capture" and status == 200:
                try:
                    photo = self.save_capture(response)
                except (OSError, HTTPException) as error:
                    self.log_error("Capture transfer failed: %s", error)
                    self.respond(502, TEXT, b"Could not save the photo on this device.")
                    return
                self.respond(200, "application/json", json.dumps({
                    "filename": photo.name,
                    "url": f"/captures/{photo.name}",
                    "preview": photo.suffix == ".jpg",
                }).encode())
                return
            elif path == "/capture" and 200 <= status < 300:
                self.respond(502, TEXT, b"RoverVision did not return a photo.")
                return
        except (OSError, HTTPException):
            self.respond(502, TEXT, b"No response from RoverVision. Command outcome is unconfirmed.")
            return
        finally:
            connection.close()

        if status == 409:
            self.respond(409, TEXT, b"The camera is busy with another command. Try again when it finishes.")
        elif status == 202:
            self.respond(202, TEXT)
        elif 200 <= status < 300:
            self.respond(204, TEXT)
        elif status in (404, 405, 501):
            self.respond(501, TEXT, b"The configured RoverVision service does not expose this command.")
        else:
            self.respond(502, TEXT, f"RoverVision returned HTTP {status}.".encode())


def endpoint_address(value):
    try:
        url = urlsplit("//" + value)
        if not url.hostname or url.username is not None or url.path or url.query or url.fragment:
            raise ValueError
        port = url.port if url.port is not None else 8080
        if port == 0:
            raise ValueError
        return url.hostname, port
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use a hostname or IP, optionally followed by :port.") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", nargs="?", default=DEFAULT_MEDIA_ADDRESS,
                        type=endpoint_address, metavar="MEDIA_HOST[:PORT]",
                        help="processed WebRTC media endpoint (default: %(default)s)")
    parser.add_argument("--pi", required=True, type=endpoint_address, metavar="PI_HOST[:PORT]",
                        help="RoverVision camera control endpoint")
    args = parser.parse_args()
    page = Path(__file__).with_name("index.html").read_bytes()
    handler = partial(ReceiverHandler, media=args.media, pi=args.pi, page=page)
    with ThreadingHTTPServer(("127.0.0.1", LOCAL_PORT), handler) as server:
        print(f"Open http://127.0.0.1:{LOCAL_PORT}. Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
