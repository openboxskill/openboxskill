import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from capabilities.manager import CapabilityManager
from tools.skill_bridge import build_skill_tools


def _wechat_capabilities(tmp_path: Path) -> tuple[CapabilityManager, Path]:
    root = tmp_path / "skills"
    skill = root / "fetch-wechat-article"
    script = skill / "scripts" / "fetch.mjs"
    script.parent.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: fetch-wechat-article\n"
        "description: Fetch WeChat public account articles\n"
        "---\n",
        encoding="utf-8",
    )
    script.write_text("// test fixture\n", encoding="utf-8")
    return (
        CapabilityManager(
            tmp_path / "capabilities.json",
            skill_roots=[root],
        ),
        script,
    )


def _success(stdout: str = "# Article\n\nBody"):
    return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def test_builds_wechat_tool_from_enabled_user_skill(tmp_path: Path):
    manager, script = _wechat_capabilities(tmp_path)
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return _success("article body")

    tools = build_skill_tools(
        manager,
        node_executable="node",
        runner=runner,
    )

    assert [tool.name for tool in tools] == ["fetch_wechat_article"]

    result = tools[0].invoke(
        {
            "url": "https://mp.weixin.qq.com/s/example",
            "output_format": "text",
        }
    )

    assert result == "article body"
    command, options = calls[0]
    assert command == [
        "node",
        str(script.resolve()),
        "https://mp.weixin.qq.com/s/example",
        "--text",
    ]
    assert options["shell"] is False
    assert options["timeout"] == 45


def test_disabled_wechat_skill_is_not_registered_and_persists(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)
    skill_id = manager.snapshot()["skills"][0]["id"]
    manager.set_skill_enabled(skill_id, False)

    reloaded = CapabilityManager(
        manager.path,
        skill_roots=manager.skill_roots,
    )

    assert build_skill_tools(
        reloaded,
        node_executable="node",
        runner=lambda *args, **kwargs: _success(),
    ) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://mp.weixin.qq.com/s/example",
        "https://example.com/s/article",
        "https://mp.weixin.qq.com.evil.test/s/article",
        "https://user:password@mp.weixin.qq.com/s/article",
        "https://mp.weixin.qq.com/not-an-article",
    ],
)
def test_wechat_tool_rejects_untrusted_urls(tmp_path: Path, url: str):
    manager, _script = _wechat_capabilities(tmp_path)
    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: _success(),
    )[0]

    with pytest.raises(ValueError, match="WeChat article URL"):
        tool.invoke({"url": url, "output_format": "markdown"})


def test_wechat_tool_rejects_unknown_output_format(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)
    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: _success(),
    )[0]

    with pytest.raises(ValueError, match="output format"):
        tool.invoke(
            {
                "url": "https://mp.weixin.qq.com/s/example",
                "output_format": "html",
            }
        )


def test_wechat_tool_bounds_output(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)
    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: _success("x" * 130_000),
    )[0]

    result = tool.invoke(
        {
            "url": "https://mp.weixin.qq.com/s/example",
            "output_format": "text",
        }
    )

    assert len(result) < 121_000
    assert result.endswith("[内容过长，已截断]")


def test_wechat_tool_removes_leaked_js_content_wrapper(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)
    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: _success(
            'id="js_content" style="visibility: hidden; opacity: 0; ">\n\n'
            "Article body"
        ),
    )[0]

    result = tool.invoke(
        {
            "url": "https://mp.weixin.qq.com/s/example",
            "output_format": "text",
        }
    )

    assert result == "Article body"


def test_wechat_tool_reports_safe_process_failure(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)
    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: SimpleNamespace(
            returncode=2,
            stdout="",
            stderr="network blocked\nsecret detail",
        ),
    )[0]

    with pytest.raises(RuntimeError, match="network blocked"):
        tool.invoke(
            {
                "url": "https://mp.weixin.qq.com/s/example",
                "output_format": "text",
            }
        )


def test_wechat_tool_reports_timeout(tmp_path: Path):
    manager, _script = _wechat_capabilities(tmp_path)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    tool = build_skill_tools(
        manager,
        node_executable="node",
        runner=timeout,
    )[0]

    with pytest.raises(RuntimeError, match="timed out"):
        tool.invoke(
            {
                "url": "https://mp.weixin.qq.com/s/example",
                "output_format": "json",
            }
        )


def test_missing_node_or_entrypoint_does_not_register_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager, script = _wechat_capabilities(tmp_path)
    monkeypatch.setattr("tools.skill_bridge.shutil.which", lambda _name: None)

    assert build_skill_tools(manager) == []

    script.unlink()
    assert build_skill_tools(
        manager,
        node_executable="node",
        runner=lambda *args, **kwargs: _success(),
    ) == []
