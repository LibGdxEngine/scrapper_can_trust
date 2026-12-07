"""Offline tests of how the agent is put together (no model or browser calls)."""

import asyncio
import re
import subprocess
import sys
from pathlib import Path

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from marketing.agents.market_research import agent as ra
from marketing.agents.market_research import prompts
from marketing.core import registry
from marketing.core.prompt_parts import TODAY_LINE
from marketing.core.workspace import Workspace, WriteOnlyBackend, file_access, write_only_to
from marketing.tools import Toolbox


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture
def captured(monkeypatch):
    """Capture the arguments build_agent passes to create_deep_agent."""
    seen = {}

    def fake_create_deep_agent(**kwargs):
        seen.update(kwargs)
        return "agent"

    monkeypatch.setattr(ra, "create_deep_agent", fake_create_deep_agent)
    return seen


def tool_names(spec):
    return {t.name for t in spec["tools"]}


def middleware_types(spec):
    return [type(m).__name__ for m in spec["middleware"]]


def test_researchers_get_the_right_tools(captured, tmp_path):
    ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path)
    subs = {s["name"]: s for s in captured["subagents"]}
    assert set(subs) == {"audience-researcher", "competitor-researcher", "keyword-researcher"}
    common = {"tavily_search", "tavily_extract", "ask_human", "read_spreadsheet"}
    for name, spec in subs.items():
        assert common <= tool_names(spec), name
    assert "google_suggest" in tool_names(subs["keyword-researcher"])
    assert "google_suggest" not in tool_names(subs["audience-researcher"])
    assert {t.name for t in captured["tools"]} == {"ask_human", "check_links"}


def test_without_browser_there_is_no_browser_middleware(captured, tmp_path):
    ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path, stagehand=None)
    assert "StagehandMiddleware" not in middleware_types(captured)
    for spec in captured["subagents"]:
        kinds = middleware_types(spec)
        assert "StagehandMiddleware" not in kinds
        assert "ModelCallLimitMiddleware" in kinds  # the last-resort limit stays


def test_keyword_researcher_has_suggest_limit(captured, tmp_path):
    ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path)
    kw = next(s for s in captured["subagents"] if s["name"] == "keyword-researcher")
    limits = [m for m in kw["middleware"] if isinstance(m, ToolCallLimitMiddleware)]
    assert any(m.tool_name == "google_suggest" for m in limits)


def test_tool_wrapper_is_applied_to_paid_tools(captured, tmp_path):
    wrapped = []

    def wrapper(t):
        wrapped.append(t.name)
        return t

    ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path, tool_wrapper=wrapper)
    assert set(wrapped) == {"tavily_search", "tavily_extract", "google_suggest"}


def test_build_agent_compiles_for_real(tmp_path):
    agent = ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path)
    assert type(agent).__name__ == "CompiledStateGraph"


def test_prompts_have_no_topic_specific_language():
    text = prompts.MAIN_PROMPT + prompts.AUDIENCE_PROMPT + prompts.COMPETITOR_PROMPT + prompts.KEYWORD_PROMPT
    # The "never translate a marker" rule quotes the Arabic marker as a bad example;
    # anywhere else it would be an old instruction.
    text = re.sub(r"Never translate a marker\..*?other markers\.", "", text, flags=re.S)
    for word in ("WhatsApp", "Egypt", "غير مؤكد", "in Arabic"):
        assert word not in text
    assert TODAY_LINE in prompts.COMPETITOR_PROMPT  # the date is added at each call


def test_prompts_forbid_translated_markers():
    for prompt in (prompts.MAIN_PROMPT, prompts.AUDIENCE_PROMPT, prompts.KEYWORD_PROMPT):
        assert "Never translate a marker" in prompt


def test_brief_must_explain_skipped_researchers():
    assert '"Researchers" section' in prompts.MAIN_PROMPT
    assert "always name the file" in prompts.MAIN_PROMPT


def test_archive_moves_old_reports(tmp_path):
    ws = Workspace("acme", clients_dir=tmp_path)
    research = ws.root / "research"
    research.mkdir(parents=True)
    (research / "old.md").write_text("x", encoding="utf-8")
    moved = ws.archive("research")
    assert not research.exists()
    assert moved == next((ws.root / "archive").glob("*/research"))
    assert len(list((ws.root / "archive").glob("*/research/old.md"))) == 1
    assert ws.archive("research") is None  # nothing left to move


def test_thread_limit_survives_crash_and_retry():
    """The limits use thread_limit because run_limit would reset on retry."""
    state = {"runs": 0, "crashed": False}

    @tool
    def run(code: str) -> str:
        """Browser script."""
        state["runs"] += 1
        return "ok"

    @tool
    def write_file(text: str) -> str:
        """Save."""
        return "saved"

    class Flaky(FakeModel):
        async def _agenerate(self, *a, **k):
            if state["runs"] == 2 and not state["crashed"]:
                state["crashed"] = True
                raise ConnectionError("Connection error.")
            return await super()._agenerate(*a, **k)

    def call(name, i):
        args = {"code": str(i)} if name == "run" else {"text": "r"}
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"t{i}"}])

    msgs = iter([call("run", 1), call("run", 2), call("run", 3), call("run", 4),
                 call("write_file", 5), AIMessage(content="done")])
    agent = create_agent(Flaky(messages=msgs), [run, write_file], checkpointer=InMemorySaver(),
                         middleware=[ToolCallLimitMiddleware(tool_name="run", thread_limit=3,
                                                             exit_behavior="continue"),
                                     ModelCallLimitMiddleware(thread_limit=20, exit_behavior="end")])
    cfg = {"configurable": {"thread_id": "t"}}

    async def go():
        with pytest.raises(ConnectionError):
            await agent.ainvoke({"messages": [{"role": "user", "content": "go"}]}, cfg)
        return await agent.ainvoke(None, cfg)  # what "retry" in chat() does

    result = asyncio.run(go())
    assert state["runs"] == 3  # limit held across the retry
    assert any(m.type == "tool" and m.name == "write_file" for m in result["messages"])


# --- workspace, toolbox, permissions, registry -----------------------------

@pytest.mark.parametrize("bad", ["../x", "a/b", "", "Acme", "-x", r"a\b", "acme\n",
                                 "nul", "com1", "lpt9", "con"])
def test_bad_client_name_is_refused(bad, tmp_path):
    with pytest.raises(ValueError, match="Invalid client name"):
        Workspace(bad, clients_dir=tmp_path)


@pytest.mark.parametrize("good", ["acme", "a", "com10", "nul-x", "console"])
def test_good_client_names_pass(good, tmp_path):
    assert Workspace(good, clients_dir=tmp_path).client == good


def test_two_clients_get_separate_roots(tmp_path):
    a, b = Workspace("acme", clients_dir=tmp_path), Workspace("globex", clients_dir=tmp_path)
    assert a.root == tmp_path / "acme" and b.root == tmp_path / "globex"
    a.ensure()
    assert a.downloads.is_dir() and not b.root.exists()


def test_toolbox_builds_once_wraps_paid_tools_only(tmp_path):
    wrapped = []

    def wrapper(t):
        wrapped.append(t.name)
        return t

    tb = Toolbox(tmp_path, wrap=wrapper)
    assert wrapped == []  # building the toolbox builds no tool
    names = ("search", "extract", "suggest", "ask_human", "read_spreadsheet", "check_links")
    first = tb.get(*names)
    again = tb.get(*names)
    assert all(x is y for x, y in zip(first, again))
    assert sorted(wrapped) == ["google_suggest", "tavily_extract", "tavily_search"]
    with pytest.raises(KeyError, match="Known tools"):
        tb.get("nope")


def test_write_only_to_rules():
    from deepagents.middleware.filesystem import _check_fs_permission
    rules = write_only_to("research", "downloads")
    assert _check_fs_permission(rules, "write", "/research/a/b.md") == "allow"
    assert _check_fs_permission(rules, "write", "/downloads/f.csv") == "allow"
    for path in ("/content/x.md", "/brand.md", "/researchx/a.md"):
        assert _check_fs_permission(rules, "write", path) == "deny"
    assert _check_fs_permission(rules, "read", "/brand.md") == "allow"


def test_research_agent_writes_only_to_its_folders(tmp_path):
    """A real compiled agent: the lead and a subagent each try to write everywhere.

    Dot-names ("/.x.md", "/content/.n.md") match no permission glob, so they
    are the backend's to refuse (WriteOnlyBackend).
    """
    (tmp_path / ".keep.md").write_text("original", encoding="utf-8")

    def write(path, i):
        return AIMessage(content="", tool_calls=[{"name": "write_file", "id": f"w{i}",
                                                  "args": {"file_path": path, "content": "x"}}])

    def edit(path, i):
        return AIMessage(content="", tool_calls=[{"name": "edit_file", "id": f"e{i}", "args": {
            "file_path": path, "old_string": "original", "new_string": "changed"}}])

    task = AIMessage(content="", tool_calls=[{
        "name": "task", "id": "t0",
        "args": {"subagent_type": "keyword-researcher", "description": "write files"}}])
    msgs = iter([
        task,
        write("/research/sub.md", 1), write("/content/sub.md", 2), write("/.sub.md", 3),
        write("/research/.sub-ok.md", 4), edit("/.keep.md", 5), AIMessage(content="sub done"),
        write("/research/x.md", 10), write("/downloads/d.csv", 11),
        write("/content/x.md", 12), write("/brand.md", 13),
        write("/.x.md", 14), write("/.hidden/x.md", 15), write("/content/.n.md", 16),
        write("/research/.ok.md", 17), write("/research/a/b/c.md", 18), edit("/.keep.md", 19),
        AIMessage(content="done"),
    ])
    agent = ra.build_agent(root=tmp_path, model=FakeModel(messages=msgs))
    result = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]},
                                       {"configurable": {"thread_id": "p"}}))
    assert result["messages"][-1].text == "done"
    for rel in ("research/x.md", "research/sub.md", "downloads/d.csv", "research/.ok.md",
                "research/.sub-ok.md", "research/a/b/c.md"):
        assert (tmp_path / rel).is_file(), rel
    for rel in ("content", "brand.md", ".x.md", ".hidden", ".sub.md"):
        assert not (tmp_path / rel).exists(), rel
    assert (tmp_path / ".keep.md").read_text(encoding="utf-8") == "original"
    denied = [m for m in result["messages"] if m.type == "tool" and "permission denied" in m.text]
    assert len(denied) == 6  # the lead's six; the subagent's run in its own thread


def test_build_agent_creates_its_folders(tmp_path):
    ra.build_agent(model=FakeModel(messages=iter([])), root=tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["downloads", "research"]
    ws = Workspace("acme", clients_dir=tmp_path)  # an empty research/ is not archived
    ra.build_agent(model=FakeModel(messages=iter([])), root=ws.root)
    assert ws.archive("research") is None and not (ws.root / "archive").exists()


@pytest.mark.parametrize("path", ["/.x.md", "/.hidden/x.md", "/content/.n.md", "/brand.md",
                                  "/research", "/researchx/a.md", "/large_tool_results/.x",
                                  "/conversation_history/.h/x.md"])
def test_write_only_backend_refuses(path, tmp_path):
    backend = WriteOnlyBackend(tmp_path, ["research"])
    target = tmp_path / path.lstrip("/")
    assert backend.write(path, "x").error and not target.exists()
    assert asyncio.run(backend.awrite(path, "x")).error and not target.exists()
    assert backend.upload_files([(path, b"x")])[0].error == "permission_denied"
    assert asyncio.run(backend.aupload_files([(path, b"x")]))[0].error == "permission_denied"
    assert not target.exists()


def test_write_only_backend_refuses_edit_and_delete_outside(tmp_path):
    backend = WriteOnlyBackend(tmp_path, ["research"])
    keep = tmp_path / ".hidden" / "keep.md"
    keep.parent.mkdir()
    keep.write_text("original", encoding="utf-8")
    assert backend.edit("/.hidden/keep.md", "original", "changed").error
    assert asyncio.run(backend.aedit("/.hidden/keep.md", "original", "changed")).error
    assert backend.delete("/.hidden/keep.md").error
    assert asyncio.run(backend.adelete("/.hidden")).error
    assert keep.read_text(encoding="utf-8") == "original"
    assert backend.read("/.hidden/keep.md").error is None  # reads stay allowed


def test_write_only_backend_allows_own_folders_and_offloads(tmp_path):
    """deepagents' own offloads write straight to the backend under these names."""
    backend = WriteOnlyBackend(tmp_path, ["research", "downloads"])
    for path in ("/research/.ok.md", "/research/a/b/c.md", "/downloads/f.csv",
                 "/large_tool_results/toolu_01abc",
                 "/conversation_history/session_0123abcd.md"):
        assert backend.write(path, "x").error is None, path
        assert (tmp_path / path.lstrip("/")).is_file(), path
    assert asyncio.run(backend.aedit("/research/a/b/c.md", "x", "y")).error is None
    media = backend.upload_files([("/conversation_history/media/0123abcd.png", b"png"),
                                  ("/.x.png", b"png")])
    assert [r.error for r in media] == [None, "permission_denied"]
    assert (tmp_path / "conversation_history" / "media" / "0123abcd.png").read_bytes() == b"png"
    assert backend.delete("/research/a/b/c.md").error is None


def test_file_access_gives_backend_and_rules(tmp_path):
    access = file_access(tmp_path, "content", subfolders=("content/drafts",))
    assert isinstance(access["backend"], WriteOnlyBackend)
    assert access["permissions"] == write_only_to("content")
    assert (tmp_path / "content" / "drafts").is_dir()


LONG_PREFIX = "\\\\?\\"


@pytest.mark.skipif(sys.platform != "win32", reason="the long-path prefix exists only on Windows")
def test_backend_tolerates_long_path_prefix_from_resolve(tmp_path, monkeypatch):
    """The parallel-write race, made deterministic.

    On Windows, Path.resolve() keeps the long-path prefix when a folder on the
    path is created between its two internal lookups (e.g. by a parallel
    write_file). Here resolve() always returns the prefixed form for the
    target: the plain FilesystemBackend raises "outside root", ours writes.
    """
    from deepagents.backends import FilesystemBackend

    real_resolve = Path.resolve

    def prefixed(self, strict=False):
        out = real_resolve(self, strict=strict)
        return Path(LONG_PREFIX + str(out)) if out.name == "x.md" else out

    monkeypatch.setattr(Path, "resolve", prefixed)
    plain = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    with pytest.raises(ValueError, match="outside root"):
        plain.write("/content/x.md", "x")
    guarded = WriteOnlyBackend(tmp_path, ["content"])
    assert guarded.write("/content/x.md", "x").error is None
    assert guarded.write("/brand/x.md", "x").error  # the folder check still applies
    monkeypatch.undo()
    assert (tmp_path / "content" / "x.md").read_text(encoding="utf-8") == "x"
    assert not (tmp_path / "brand").exists()


def test_parallel_backend_writes_into_new_nested_folders(tmp_path):
    """The real race, no pre-created folders: 12 threads write into missing a/b/ at once.

    On this Windows machine the plain FilesystemBackend failed ~9% of such
    rounds ("outside root directory"); a regression would show within 100 rounds.
    """
    import threading

    for i in range(100):
        backend = WriteOnlyBackend(tmp_path / f"r{i}", ["content"])
        barrier, errors = threading.Barrier(12), []

        def go(k):
            barrier.wait(timeout=10)
            try:
                if error := backend.write(f"/content/drafts/a/b/x{k}.md", "x").error:
                    errors.append(error)
            except Exception as exc:  # the race raised ValueError out of the backend
                errors.append(repr(exc))

        threads = [threading.Thread(target=go, args=(k,)) for k in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == [], errors
        assert len(list((tmp_path / f"r{i}" / "content" / "drafts" / "a" / "b").iterdir())) == 12


def _write_calls(paths, prefix="w"):
    return AIMessage(content="", tool_calls=[
        {"name": "write_file", "id": f"{prefix}{k}", "args": {"file_path": p, "content": p}}
        for k, p in enumerate(paths)])


@pytest.mark.skipif(sys.platform != "win32", reason="the long-path prefix exists only on Windows")
def test_prefixed_in_root_resolution_still_writes(tmp_path, monkeypatch):
    """The parent's _resolve_path returns a prefixed path that IS inside root.

    Without normalising it, _real_path() (relative to the unprefixed cwd)
    fails, and both the permission layer and the backend refuse the write
    ("cannot resolve"). Driven through a compiled agent's write_file tool.
    """
    from deepagents.backends import FilesystemBackend

    from marketing.agents.content import agent as ca

    original = FilesystemBackend._resolve_path

    def prefixed(self, key):
        return Path(LONG_PREFIX + str(original(self, key)))

    root = tmp_path / "client"
    msgs = iter([_write_calls(["/content/drafts/a/x.md"]), AIMessage(content="done")])
    agent = ca.build_agent(root=root, model=FakeModel(messages=msgs))
    monkeypatch.setattr(FilesystemBackend, "_resolve_path", prefixed)
    result = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]},
                                       {"configurable": {"thread_id": "p"}}))
    replies = [m.text for m in result["messages"] if m.type == "tool"]
    backend = WriteOnlyBackend(root, ["content"])
    assert backend._real_path("/content/b.md") == "/content/b.md"
    assert backend.write("/brand.md", "x").error  # the folder check still applies
    monkeypatch.undo()
    assert replies == ["Updated file /content/drafts/a/x.md"]
    assert (root / "content" / "drafts" / "a" / "x.md").read_text(encoding="utf-8") == \
        "/content/drafts/a/x.md"
    assert not (root / "brand.md").exists()


def test_parallel_write_file_tool_calls_into_new_nested_folders(tmp_path):
    """12 write_file calls in ONE model message, through the permission layer and the backend.

    The folders a/b/ do not exist yet, so the calls race to create them.
    """
    from marketing.agents.content import agent as ca

    for i in range(30):
        root = tmp_path / f"r{i}"
        paths = [f"/content/drafts/a/b/x{k}.md" for k in range(12)]
        msgs = iter([_write_calls(paths, prefix=f"r{i}w"), AIMessage(content="done")])
        agent = ca.build_agent(root=root, model=FakeModel(messages=msgs))
        result = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]},
                                           {"configurable": {"thread_id": f"t{i}"}}))
        replies = [m.text for m in result["messages"] if m.type == "tool"]
        assert sorted(replies) == sorted(f"Updated file {p}" for p in paths), replies
        assert len(list((root / "content" / "drafts" / "a" / "b").iterdir())) == 12


def test_existing_folder_in_another_case(tmp_path):
    """A hand-made Content/ is the content folder on Windows (normcase), not on POSIX."""
    from marketing.agents.content import agent as ca

    (tmp_path / "Content").mkdir()
    (tmp_path / "Research").mkdir()
    msgs = iter([_write_calls(["/content/x.md"], "a"), _write_calls(["/brand.md"], "b"),
                 _write_calls(["/Research/x.md"], "c"), AIMessage(content="done")])
    agent = ca.build_agent(root=tmp_path, model=FakeModel(messages=msgs))
    result = asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "go"}]},
                                       {"configurable": {"thread_id": "p"}}))
    replies = [m.text for m in result["messages"] if m.type == "tool"]
    assert replies[0] == "Updated file /content/x.md"
    assert all("permission denied" in r for r in replies[1:]), replies
    assert (tmp_path / "content" / "x.md").is_file()
    assert not (tmp_path / "brand.md").exists() and not (tmp_path / "Research" / "x.md").exists()
    if sys.platform == "win32":  # one folder, in its on-disk case
        assert sorted(p.name for p in tmp_path.iterdir()) == ["Content", "Research"]
        backend = WriteOnlyBackend(tmp_path, ["content"])
        assert backend.write("/Content/y.md", "y").error is None
        (tmp_path / "Large_Tool_Results").mkdir()
        assert backend.write("/large_tool_results/toolu_1", "x").error is None


def test_config_import_loads_dotenv_first():
    """A config read alone still sees .env: it imports settings (load_dotenv) first."""
    root = Path(__file__).resolve().parent.parent
    for module in ("marketing.agents.market_research.config", "marketing.agents.content.config"):
        code = (f"import sys, importlib; importlib.import_module({module!r}); "
                "print('marketing.core.settings' in sys.modules)")
        out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                             text=True, check=True).stdout.strip()
        assert out == "True", module


def test_registry_loads_research_and_refuses_unknown():
    agent_module, config = registry.load("research")
    assert callable(agent_module.build_agent)
    assert config.NAME == "research"
    with pytest.raises(KeyError, match="research"):
        registry.load("nope")


def test_two_questions_at_once_are_both_answered():
    """Two researchers may ask at the same time; a single plain answer used to crash."""
    from langgraph.types import Command
    from marketing.core.runner import answer_interrupts
    from marketing.tools.human import ask_human

    two = AIMessage(content="", tool_calls=[
        {"name": "ask_human", "args": {"question": "Q1"}, "id": "a"},
        {"name": "ask_human", "args": {"question": "Q2"}, "id": "b"}])
    agent = create_agent(FakeModel(messages=iter([two, AIMessage(content="done")])), [ask_human],
                         checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "t"}}

    async def ask(question, n, total):
        assert total == 2
        return f"answer to {question}"

    async def go():
        first = await agent.ainvoke({"messages": [{"role": "user", "content": "hi"}]}, cfg)
        assert len(first["__interrupt__"]) == 2
        resume = await answer_interrupts(first["__interrupt__"], ask)
        assert isinstance(resume, Command)
        return await agent.ainvoke(resume, cfg)

    result = asyncio.run(go())
    answers = sorted(m.content for m in result["messages"] if m.type == "tool")
    assert answers == ["answer to Q1", "answer to Q2"]
    assert result["messages"][-1].content == "done"


# --- browser profile and run lock -------------------------------------------

def test_browser_profile_is_per_client_and_outside_root(tmp_path, monkeypatch):
    from marketing.core import settings
    monkeypatch.setattr(settings, "CLIENT_PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(settings, "BROWSER_PROFILE", "per-client")
    a, b = Workspace("a", clients_dir=tmp_path), Workspace("b", clients_dir=tmp_path)
    assert a.browser_profile != b.browser_profile
    for ws in (a, b):
        # The agent can read everything under root, so cookies must not be there.
        assert not ws.browser_profile.is_relative_to(ws.root)
    monkeypatch.setattr(settings, "BROWSER_PROFILE", "shared")
    assert a.browser_profile == b.browser_profile == settings.PROFILE_DIR


def test_run_lock_refuses_a_second_run_of_the_same_agent(tmp_path):
    from marketing.core.workspace import RunLocked
    ws = Workspace("acme", clients_dir=tmp_path)
    with ws.run_lock("research"):
        with pytest.raises(RunLocked, match="already running"):
            with ws.run_lock("research"):
                pass
        with ws.run_lock("content"):  # another agent writes other folders: allowed
            pass
    with ws.run_lock("research"):  # released after the first run ends
        pass


def test_run_lock_holds_across_processes(tmp_path):
    """A second python process (a second user) cannot take a held lock."""
    ws = Workspace("acme", clients_dir=tmp_path)
    code = ("import sys; sys.path.insert(0, sys.argv[1]);"
            "from marketing.core.workspace import Workspace, RunLocked;"
            "ws = Workspace('acme', clients_dir=sys.argv[2])\n"
            "try:\n    with ws.run_lock('research'): print('got')\n"
            "except RunLocked: print('locked')")
    args = [sys.executable, "-c", code, str(Path(__file__).resolve().parent.parent), str(tmp_path)]
    with ws.run_lock("research"):
        held = subprocess.run(args, capture_output=True, text=True, timeout=60)
    free = subprocess.run(args, capture_output=True, text=True, timeout=60)
    assert held.stdout.strip() == "locked", held.stderr
    assert free.stdout.strip() == "got", free.stderr
