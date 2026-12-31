"""AST 静态门禁：拦截 async 函数中漏 await 的协程方法调用。

Ruff 的 RUF006 只检查 asyncio.create_task 返回值未保存引用，抓不到
editor.click() / locator.count() 这类漏 await（Ruff 0.11 无对应规则）。
这里用 AST 检查项目内声明为 async 的方法名集合，在 async def 内裸调用
同名属性方法（非 super() 等同步调用）且未 await 时直接报错。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _collect_async_method_names(tree: ast.AST) -> set[str]:
    names = {"count", "is_visible", "click", "fill", "press", "type", "inner_text", "input_value", "text_content", "goto", "reload", "wait_for_timeout", "screenshot", "close", "evaluate", "json", "text"}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            names.add(node.name)
    return names


def find_unawaited_calls(source: str, filename: str = "<test>") -> list[str]:
    tree = ast.parse(source, filename=filename)
    # 业务代码里几乎不会同步调用的常见 Playwright/HTTP 异步方法名
    browser_async_methods = {
        "click", "fill", "press", "type", "wait_for_timeout", "goto",
        "reload", "screenshot", "evaluate", "close", "json", "text",
        "count", "is_visible", "is_checked", "is_enabled", "is_disabled",
        "inner_text", "text_content", "input_value", "get_attribute",
        "wait_for_selector", "wait_for_load_state", "query_selector",
        "query_selector_all", "new_page", "new_context",
        "launch_persistent_context", "storage_state", "add_init_script",
    }
    issues: list[str] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.async_depth = 0

        def visit_AsyncFunctionDef(self, node):
            self.async_depth += 1
            for decorator in node.decorator_list:
                self.visit(decorator)
            for stmt in node.body:
                self.visit(stmt)
            self.async_depth -= 1

        def visit_FunctionDef(self, node):
            # 同步嵌套函数里不能裸调协程方法（除了显式返回 coroutine 的工厂）
            prev = self.async_depth
            self.async_depth = 0
            for stmt in node.body:
                self.visit(stmt)
            self.async_depth = prev

        def visit_Call(self, node):
            if self.async_depth > 0 and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in browser_async_methods:
                    # 检查父节点是否直接 Await；由上层 visit_Await 标记
                    parent = getattr(node, "_parent", None)
                    if not isinstance(parent, (ast.Await,)):
                        # lambda 里返回 coroutine 给 run_async_with_timeout 是合法的
                        if not isinstance(parent, ast.Lambda):
                            # 赋值给变量再 await 是合法的：x = editor.input_value() 若漏 await 仍是 bug
                            issues.append(f"{filename}:{node.lineno}: 未 await 的异步方法 {attr}()")
            self.generic_visit(node)

        def visit_Lambda(self, node):
            prev = self.async_depth
            self.async_depth = 0
            self.visit(node.body)
            self.async_depth = prev

    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            child._parent = parent
    Visitor().visit(tree)
    return issues


def test_guard_detects_missing_await_on_comment_patterns():
    bad = (
        "async def f(locator, editor, page):\n"
        "    if locator.count():\n"
        "        editor.click()\n"
        "        editor.fill('x')\n"
        "        page.wait_for_timeout(300)\n"
        "        editor.press('Enter')\n"
    )
    issues = find_unawaited_calls(bad)
    assert len(issues) == 5, issues


def test_guard_accepts_properly_awaited_calls():
    good = (
        "async def f(locator, editor, page):\n"
        "    if await locator.count():\n"
        "        await editor.click()\n"
        "        await editor.fill('x')\n"
        "        await page.wait_for_timeout(300)\n"
        "        await editor.press('Enter')\n"
    )
    assert find_unawaited_calls(good) == []


def test_comment_ops_has_no_unawaited_playwright_calls():
    src = (ROOT / "comment_ops.py").read_text(encoding="utf-8")
    assert find_unawaited_calls(src, "comment_ops.py") == []
