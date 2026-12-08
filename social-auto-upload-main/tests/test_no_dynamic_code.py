# -*- coding: utf-8 -*-
"""守卫测试：服务端不允许动态执行代码。

蚁小二把远程 RPA 包直接丢进主进程的 ``vm.runInThisContext``，等于把更新
通道变成"给主进程送 RCE"。本项目的等价能力是：

* 页面自动化逻辑**内置**在 ``uploader/*``（代码随版本发布，可 review）；
* 改版兜底用 ``selector_adapters`` 的**签名数据包**（YAML：选择器 + 断言），
  只描述"找什么元素"，没有任何执行能力。

这两条要长期成立，就得有自动化守卫——否则某天有人为了"热更新方便"再塞一个
`eval` 进来，没有任何东西会提醒他。这个测试就是那个提醒。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: 允许出现这些标识符的目录（测试工具自身需要构造/检测它们）
SKIP_DIRS = {
    "tests", "tools", "venv", "node_modules", "__pycache__", "_re", "debug",
    "sau_frontend", "cookies", "cookiesFile", "videoFile", "videos", "db",
    "logs", "deploy", "migrations", "uploadFile", "dm_media",
}

#: 直接调用即等于"在本进程执行任意代码"的内建函数
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}

#: 出现即视为把外部字符串当代码跑
FORBIDDEN_TOKENS = ("runInThisContext", "new Function(", "child_process.exec")


def _python_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*.py"):
        parts = set(path.relative_to(ROOT).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        files.append(path)
    return files


def test_no_dynamic_code_execution_in_server_modules():
    offenders: list[str] = []
    for path in _python_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for token in FORBIDDEN_TOKENS:
            if token in text:
                offenders.append(f"{path.relative_to(ROOT)}: 出现 {token}")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            # 只抓裸名的内建调用；re.compile / Pattern.compile 这类属性调用不算
            if not (isinstance(func, ast.Name) and func.id in FORBIDDEN_CALLS):
                continue
            if func.id == "__import__" and node.args:
                first = node.args[0]
                # __import__("os") 这种字面量懒加载不是"把外部字符串当代码跑"
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    continue
            offenders.append(
                f"{path.relative_to(ROOT)}:{node.lineno}: 调用 {func.id}()"
            )
    assert not offenders, "服务端禁止动态执行代码：\n" + "\n".join(offenders[:10])


def test_selector_packs_are_data_not_code():
    """适配包必须是 YAML/JSON 文本，且解析后只允许描述性字段。"""
    import selector_adapters

    text = "\n".join(
        f"- selector: {item['selector']}\n  assert: {item.get('assert', 'visible')}\n  timeout: 8000"
        for item in selector_adapters.BUILTIN["douyin"]
    )
    parsed = selector_adapters._parse_simple_yaml(text)
    assert parsed
    for entry in parsed:
        assert set(entry) <= {"selector", "assert", "timeout", "label", "note"}
        assert isinstance(entry["selector"], str)


def test_remote_adapter_refresh_requires_tls(monkeypatch):
    """远端适配源必须 https（回环例外），否则直接拒绝，不发请求。"""
    import selector_adapters

    monkeypatch.setenv("FLOWOPS_ADAPTER_URL", "http://adapters.example.com")
    monkeypatch.setenv("FLOWOPS_ADAPTER_KEY", "k")
    result = selector_adapters.refresh_from_remote()
    assert result["updated"] == 0
    assert "https" in result["error"]

    monkeypatch.setenv("FLOWOPS_ADAPTER_URL", "https://adapters.example.com")
    # 合法的 https 配置不会在 URL 这一关被拦下（后面的网络失败是另一回事）
    allowed, reason = selector_adapters._remote_url_allowed(
        "https://adapters.example.com"
    )
    assert allowed, reason
