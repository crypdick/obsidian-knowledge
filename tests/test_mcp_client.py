"""Client mode uses the actual HTTP SDK and never delegates failures to local storage."""

import io
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from mcp import ClientSession
from mcp.types import BlobResourceContents, EmbeddedResource

from lib.vault_index import cli, mcp_client
from lib.vault_index.mcp_server import BearerAuth, create_http_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    config = tmp_path / "client.yaml"
    token = tmp_path / "token"
    access = "example"
    token.write_text(access + "\n")
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_CACHE_ROOT", str(tmp_path / "cache"))
    config.write_text(f"url: http://localhost:8000/mcp\ntoken_file: {token}\n")
    registry = tmp_path / "vaults.yaml"
    registry.write_text(f"vaults: [{tmp_path}]\nwrite_command: [must-not-run]")
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_VAULTS_CONFIG", str(registry))
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_SKIP_OLLAMA_PROBE", "1")
    original = httpx.AsyncClient

    @asynccontextmanager
    async def http(**kwargs):
        app = create_http_app(remote)
        app.add_middleware(BearerAuth, token=access)
        async with app.router.lifespan_context(app):
            async with original(transport=httpx.ASGITransport(app=app), **kwargs) as session:
                yield session

    monkeypatch.setattr(httpx, "AsyncClient", http)

    def run(*args, stdin=b""):
        monkeypatch.setattr(sys, "argv", ["obsidian-knowledge", *args])
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin)))
        return cli.main()

    return run


def test_file_roundtrip(client, tmp_path, capsysbinary):
    data = b"\xff\r\n\x00"
    assert client("write", "blob.bin", stdin=data) == 0
    assert not (tmp_path / "blob.bin").exists()
    assert b"Wrote and verified" in capsysbinary.readouterr().out
    assert client("read", "blob.bin") == 0
    assert capsysbinary.readouterr().out == data
    with pytest.raises(ValueError, match="vault_write"):
        client("write", "blob.bin", stdin=b"second")
    assert client("write", "note.md", stdin=b"before") == 0
    assert client("append", "note.md", "--inline", stdin=b" and after") == 0
    assert client("patch", "note.md", "before", "start") == 0
    assert (tmp_path / "remote/note.md").read_bytes() == b"start and after"
    assert client("list") == 0
    assert client("papercut", "sample", "--repository", "alice/example") == 0
    assert (tmp_path / "remote/wiki/repos/alice/example/PAPERCUTS.md").exists()
    with pytest.raises(ValueError, match="fixed vault"):
        client("write", "unsafe.md", "--vault", str(tmp_path))
    (tmp_path / "token").write_text("wrong")
    with pytest.raises(ValueError, match="No local fallback"):
        client("write", "wrong.md", stdin=b"no")
    assert not (tmp_path / "remote/wrong.md").exists()
    assert client("--local", "read", "token") == 0


def test_remote_search(client, tmp_path, capsys):
    from lib.vault_index.index_worker import foreground_reindex

    (tmp_path / "remote/orchid.md").write_text("orchids")
    (tmp_path / "remote/field notes").mkdir()
    (tmp_path / "remote/field notes/lilies.md").write_text("lilies")
    foreground_reindex(tmp_path / "remote")
    assert client("reindex", "--path", "orchid.md", "--timeout-seconds", "10") == 0
    assert "Queued" in capsys.readouterr().out
    assert client("search-status") == 0
    assert json.loads(capsys.readouterr().out)["freshness"]["worker_running"] is False
    assert client("search", "orchids", "--json", "--all", "--top-k", "1") == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["hits"][0]["path"] == "orchid.md"
    assert "No index worker" in output.err and "degraded" in output.err
    assert client("search", "orchids OR lilies", "--path", "field notes/", "--json", "--all") == 0
    assert [hit["path"] for hit in json.loads(capsys.readouterr().out)["hits"]] == ["field notes/lilies.md"]
    assert client("search", "orchids", "--mode", "keyword", "--explain") == 0
    output = capsys.readouterr()
    assert "Mode: keyword" in output.out and "Time (ms):" in output.out
    assert "orchid.md" in output.out and "degraded" not in output.err
    assert client("search", "orchids", "--mode", "keyword", "--explain", "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["diagnostics"]["timings_ms"]["total"] >= 0
    assert report["hits"][0]["excerpts"][0]["text"] == "orchids"
    assert report["degraded_reason"] is None
    assert client("remember", "orchids") == 0
    assert "Potential homes:" in capsys.readouterr().out
    assert client("doctor", "--query", "orchids") == 0
    assert client("doctor", "--query", "nonexistentword") == 2
    assert client("search-update", "--force") == 0


@pytest.mark.parametrize(
    ("args", "data", "params"),
    [
        (["audit"], b"", {}),
        (["audit", "--index-coverage"], b"", {"index_coverage": True}),
        (
            ["links", "--format=json"],
            b"[]",
            {"unresolved": [], "apply": False, "output_format": "json", "include_stubs": False},
        ),
        (["index", "wiki/index.md"], b"{}", {"path": "wiki/index.md", "review": {}, "apply": False}),
        (["questions", "--report"], b"", {"report": True, "apply": False}),
        (["frontmatter", "--apply", "a.md"], b"", {"paths": ["a.md"]}),
    ],
)
def test_garden_adapters(client, monkeypatch, args, data, params, capsys):
    async def invoke(config, tool, request, seconds):
        assert tool == "vault_garden_" + args[0] and request == params
        return {"exit_code": 1, "stdout": "report", "stderr": "review"}

    monkeypatch.setattr(mcp_client, "invoke", invoke)
    assert client("garden", *args, stdin=data) == 1
    assert capsys.readouterr() == ("report", "review")
    with pytest.raises(ValueError, match="must target"):
        client("garden", "questions", "--report", "other.md")


def test_invalid_client(client, tmp_path):
    for url in ["http://unsafe.example/mcp", "https://user@unsafe.example/mcp"]:
        with pytest.raises(ValueError):
            mcp_client.ClientConfig(url=url)
    assert not mcp_client.ClientConfig(url="https://example.org/mcp").headers()
    (tmp_path / "token").write_text(" ")
    with pytest.raises(ValueError, match="Invalid MCP token"):
        client("info")
    (tmp_path / "client.yaml").unlink()
    (tmp_path / "client.yaml").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="Broken MCP"):
        client("read", "note.md")


def test_invalid_replies(client, monkeypatch, capsys):
    reply = SimpleNamespace(isError=False, structuredContent=None, content=[])

    async def response(*args):
        return reply

    monkeypatch.setattr(ClientSession, "call_tool", response)
    with pytest.raises(ValueError, match="structured"):
        client("info")
    reply.structuredContent = {}
    with pytest.raises(ValueError, match="Missing preview PNG"):
        client("preview", "a.md")
    with pytest.raises(ValueError, match="Missing MCP file"):
        client("read", "a")
    reply.content = [
        EmbeddedResource(type="resource", resource=BlobResourceContents(uri="file:///a", blob="YQ=="))
    ]
    with pytest.raises(ValueError, match="checksum"):
        client("read", "a")
    reply.structuredContent = {"index": "deferred", "path": "test.md"}
    assert client("write", "test.md") == 0
    assert "deferred" in capsys.readouterr().err
    reply.structuredContent = {"mode": "hybrid", "degraded_reason": None, "hits": []}
    assert client("search", "q") == 0


def test_remote_inspection_and_guarded_writes(client, tmp_path, capsys):
    root = tmp_path / "remote"
    assert client("mkdir", "a") == 0
    assert (root / "a").is_dir()
    assert client("write", "a/1.md", stdin=b"old x\n") == 0
    assert client("copy", "a/1.md", "a/2.md") == 0
    assert (root / "a/2.md").read_bytes() == b"old x\n"
    capsys.readouterr()
    assert (
        client(
            "list", "a", "--all-pages", "--paths-only", "--type", "file", "--limit", "1", "--include", "*.md"
        )
        == 0
    )
    assert capsys.readouterr().out == "a/1.md\na/2.md\n"
    assert client("read-text", "a/1.md", "--tail", "1", "--number") == 0
    assert capsys.readouterr().out == "a/1.md:1:old x\n"
    assert client("read-text", "a/1.md", "--lines", "1:") == 0
    assert json.loads(capsys.readouterr().out)["entries"][0]["text"] == "old x\n"
    assert client("rg", "-il", "old") == 0
    assert json.loads(capsys.readouterr().out)["files"] == ["a/1.md", "a/2.md"]
    assert client("stat", "a/1.md", "--sha256") == 0
    digest = json.loads(capsys.readouterr().out)["entries"][0]["sha256"]
    assert client("write", "a/1.md", "--replace", "--expected-sha256", digest, stdin=b"first second") == 0
    with pytest.raises(ValueError, match="vault_write"):
        client("write", "a/1.md", "--replace", "--expected-sha256", digest, stdin=b"stale")
    edits = [{"old_str": "first", "new_str": "1"}, {"old_str": "second", "new_str": "2"}]
    assert client("patch", "a/1.md", "--edits-json", json.dumps(edits)) == 0
    assert (root / "a/1.md").read_bytes() == b"1 2"


def test_old_server_rejects_unsupported_parameters_before_dispatch(client, monkeypatch, tmp_path, mocker):
    note = tmp_path / "remote/note"
    note.write_text("existing")

    async def legacy_catalog(self, **kwargs):
        return SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name="vault_write",
                    inputSchema={"properties": {"path": {}, "content": {}, "replace": {}, "encoding": {}}},
                ),
                SimpleNamespace(name="vault_search", inputSchema={"properties": {"query": {}}}),
            ]
        )

    monkeypatch.setattr(ClientSession, "list_tools", legacy_catalog)
    dispatch = mocker.spy(ClientSession, "call_tool")
    local = mocker.spy(cli, "run_host_write_command")
    with pytest.raises(
        ValueError, match="MCP vault_write does not advertise expected_sha256; upgrade server"
    ):
        client("write", "note", "--replace", "--expected-sha256", "0" * 64, stdin=b"guarded")
    with pytest.raises(ValueError, match="MCP vault_search does not advertise path; upgrade server"):
        client("search", "note", "--path", "wiki")
    with pytest.raises(ValueError, match="MCP vault_list does not advertise include; upgrade server"):
        client("list", "--include", "*.md")
    with pytest.raises(ValueError, match="MCP vault_patch does not advertise edits; upgrade server"):
        client("patch", "note", "--edits-json", '[{"old_str":"existing","new_str":"edited"}]')
    dispatch.assert_not_called()
    local.assert_not_called()
    assert note.read_text() == "existing"
    assert client("write", "note", "--replace", stdin=b"ordinary") == 0
    assert note.read_text() == "ordinary"


def test_mixed_discovery_errors_stay_redacted(client, monkeypatch):
    async def broken_catalog(self, **kwargs):
        nested = ExceptionGroup("discovery", [ValueError("upgrade server: private detail")])
        raise ExceptionGroup("transport", [nested, httpx.ReadError("private endpoint")])

    monkeypatch.setattr(ClientSession, "list_tools", broken_catalog)
    with pytest.raises(ValueError) as error:
        client("search", "note", "--path", "wiki")
    assert (
        str(error.value)
        == "MCP vault_search request failed; check endpoint and authentication. No local fallback."
    )


def test_bad_listing_offset_cannot_loop(client, monkeypatch):
    async def invoke(config, tool, params, seconds):
        assert params == {"path": ".", "recursive": False, "depth": 3, "offset": 0, "limit": 100}
        return {"entries": [], "next_offset": 0}

    monkeypatch.setattr(mcp_client, "invoke", invoke)
    with pytest.raises(ValueError, match="continuation"):
        client("list", "--all-pages")


def test_native_garden_reads(client, monkeypatch, tmp_path, capsys):
    from lib.vault_index.obsidian_cli import NativeObsidian

    async def run(self, command, *args):
        if command == "unresolved":
            return '[{"link":"Foo","count":1,"sources":"notes.md"}]'
        return "fixture"

    monkeypatch.setattr(NativeObsidian, "run", run)
    for command, flags in [
        ("unresolved", ["--link-contains", "Foo", "--limit", "1"]),
        ("backlinks", ["note.md"]),
        ("orphans", []),
    ]:
        assert client("--local", "garden", command, "--vault", str(tmp_path / "remote"), *flags) == 0
        expected = json.loads(capsys.readouterr().out)
        assert client("garden", command, *flags) == 0
        assert json.loads(capsys.readouterr().out) == expected
    with pytest.raises(SystemExit):
        client("garden", "unresolved", "--offset", "-1")


def test_remote_templates(client, tmp_path, capsys):
    folder = tmp_path / "remote/Templates"
    folder.mkdir()
    (folder / "daily.md").write_text('<% tp.file.move("Diary/" + tp.date.now()) %>entry')
    assert client("templates") == 0
    assert json.loads(capsys.readouterr().out) == {"templates": ["daily"]}
    assert client("create-from-template", "daily", "--date", "2028-02-29") == 0
    assert capsys.readouterr().out == "Diary/2028-02-29.md\n"
    assert (tmp_path / "remote/Diary/2028-02-29.md").read_text() == "entry"


def test_preview_roundtrip(client, monkeypatch, tmp_path, capsys):
    from lib.vault_index import mcp_preview, widget_test
    from lib.vault_index.obsidian_cli import NativeObsidian

    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_PREVIEW_HASHES", json.dumps({"a.md": "0" * 64}))

    async def image(self, command, code, raw):
        return {"renderer": "reading-view", "screenshot": "iVBORw0KGgo="}

    def synthetic(vault, path, theme, width, height, actions):
        assert path == "a.html" and theme == "dark" and width == 390 and height == 600
        assert actions == [{"selector": "button", "action": "click"}]
        return {"renderer": "synthetic", "screenshot": "iVBORw0KGgo="}

    monkeypatch.setattr(NativeObsidian, "run_json", image)
    monkeypatch.setattr(widget_test, "widget_test", synthetic)
    monkeypatch.setattr(mcp_preview, "widget_test", synthetic)
    for prefix in ([], ["--local"]):
        assert client(*prefix, "preview", "a.md") == 0
        assert json.loads(capsys.readouterr().out) == {
            "renderer": "reading-view",
            "screenshot": "iVBORw0KGgo=",
        }
        assert (
            client(
                *prefix,
                "widget-test",
                "a.html",
                "--theme",
                "dark",
                "--width",
                "390",
                "--actions",
                '[{"selector":"button","action":"click"}]',
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out) == {"renderer": "synthetic", "screenshot": "iVBORw0KGgo="}
