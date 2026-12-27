"""Widget rendering is opt-in and never sends paths, credentials or neighboring content."""

import base64
import json
import os

import httpx
import pytest

from lib.vault_index.widget_test import widget_test

SOCKET = "OBSIDIAN_KNOWLEDGE_WIDGET_SOCKET"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
RESULT = {
    "screenshot": PNG,
    "observations": [{"value": "11"}],
    "console": ["error: test"],
    "text": "11",
    "frame_height": 42,
    "content_width": 300,
}


@pytest.fixture
def widget(tmp_path, monkeypatch):
    monkeypatch.setenv(SOCKET, "/run/widget/worker.sock")
    (tmp_path / "test.html").write_text("<button>test</button>")
    return tmp_path


def mock_worker(monkeypatch, content, status=200):
    requests = []

    def handle(request):
        requests.append(request)
        if isinstance(content, Exception):
            raise content
        return httpx.Response(status, stream=httpx.ByteStream(content))

    def transport(*, uds, trust_env):
        assert uds == "/run/widget/worker.sock"
        assert not trust_env
        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "HTTPTransport", transport)
    return requests


def test_isolated_render(widget, monkeypatch):
    requests = mock_worker(monkeypatch, json.dumps(RESULT).encode())
    (widget / "private.md").write_text("private")
    action = {"selector": "input", "action": "press", "value": "ArrowRight"}
    viewport = {"theme": "dark", "width": 300, "height": 400}
    assert widget_test(widget, "test.html", **viewport, actions=[action]) == {**RESULT, **viewport}
    (request,) = requests
    assert request.method == "POST" and request.url.path == "/test"
    assert "authorization" not in request.headers
    assert json.loads(request.content) == {**viewport, "actions": [action], "html": "<button>test</button>"}


@pytest.mark.parametrize(
    "path",
    [".hidden.html", "../test.html", "automation-memory/test.html", "note.md", "link.html", "missing.html"],
)
def test_widget_path_policy(widget, path):
    (widget / "link.html").symlink_to(widget / "test.html")
    with pytest.raises(ValueError, match=r"visible|protected|HTML|symlink"):
        widget_test(widget, path)


@pytest.mark.parametrize(
    "options",
    [
        {"theme": "other"},
        {"width": 1441},
        {"height": 159},
        {"actions": [{"selector": "button", "action": "eval"}]},
        {"actions": [{"selector": "button", "action": "click", "other": "unexpected"}]},
        {"actions": [{"selector": "*", "action": "inspect"}] * 13},
    ],
)
def test_widget_options(widget, options):
    with pytest.raises(ValueError, match="validation error"):
        widget_test(widget, "test.html", **options)


def test_widget_limits_and_unconfigured(widget, monkeypatch):
    (widget / "test.html").write_bytes(b"x" * (256 * 1024 + 1))
    with pytest.raises(ValueError, match="256 KiB"):
        widget_test(widget, "test.html")
    monkeypatch.delenv(SOCKET)
    with pytest.raises(ValueError, match=SOCKET):
        widget_test(widget, "test.html")


@pytest.mark.parametrize(
    ("content", "status", "error"),
    [
        (b"queue full", 429, "isolated widget renderer busy; retry shortly"),
        (b"worker traceback", 503, "unavailable"),
        (b"deadline exceeded", 504, "timed out"),
        (httpx.ReadTimeout("timeout"), 200, "timed out"),
        (b"x" * (4 * 1024 * 1024 + 1), 200, "exceeds 4 MiB"),
        (b'{"error":"private details"}', 200, "invalid widget renderer response"),
        (b'{"error":"widget action failed","step":2}', 200, "action failed at step 2"),
        (b'{"error":"widget frame unavailable"}', 200, "frame unavailable"),
        (json.dumps({**RESULT, "screenshot": "YQ=="}).encode(), 200, "expected widget PNG"),
    ],
)
def test_worker_failures(widget, monkeypatch, content, status, error):
    mock_worker(monkeypatch, content, status)
    with pytest.raises(ValueError, match=error):
        widget_test(widget, "test.html")


@pytest.mark.skipif(not os.environ.get(SOCKET), reason="requires isolated widget test service")
def test_browser_widget(tmp_path):
    (tmp_path / "test.html").write_text("""
<!doctype html>
<style>body{margin:0}@media (max-width:400px){h2{height:90px}}</style>
<h2>Counter</h2>
<input type="range" id="slider" value="1"><button>go</button><output></output>
<script>
const out = document.querySelector('output');
slider.oninput = () => out.innerText = slider.value;
document.querySelector('button').onclick = () => out.innerText += '!';
out.style.color = getComputedStyle(parent.document.body).getPropertyValue('--text-normal');
console.log(parent.document.body.className);
fetch("https://example.invalid/").catch(() => console.error("offline"));
throw new Error("test exception");
</script>""")
    actions = [
        {"action": "input", "selector": "#slider", "value": "28"},
        {"action": "press", "selector": "#slider", "value": "ArrowRight"},
        {"action": "click", "selector": "button"},
        {"action": "inspect", "selector": "output"},
    ]
    dark = widget_test(tmp_path, "test.html", theme="dark", width=300, actions=actions)
    light = widget_test(tmp_path, "test.html", actions=actions)
    assert dark["frame_height"] > light["frame_height"] > 0
    assert dark["observations"][3]["color"] != light["observations"][3]["color"]
    for result in (dark, light):
        assert "29!" in result["text"]
        assert result["observations"][1]["value"] == "29"
        assert result["content_width"] == result["width"]
        assert "pageerror: test exception" in result["console"]
        assert "log: theme-" + result["theme"] in result["console"]
        assert "error: offline" in result["console"]
        assert len(result["screenshot"]) > 100
