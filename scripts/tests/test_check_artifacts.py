"""机械检查的正反例；所有目标产物均位于临时目录。"""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("check_artifacts", Path(__file__).parents[1] / "check_artifacts.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "demo"
        self.root.mkdir()
        self.write("plan.md", """## 任务元信息
- 状态：进行中
- 主方案：已生成
- 评审版：关闭
- Mermaid 自检：不适用
## 进度与 checkpoint
| 节点 | 确认项 | 状态 | 依据 |
|---|---|---|---|
| Phase 5 | 交付 | 待确认 | 等用户 |
""")
        self.write("demo技术方案.md", "# 方案\n正文\n## 接口\n明确契约。\n[返回](#方案)\n")

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def replace(self, old, new):
        path = self.root / "plan.md"
        self.write("plan.md", path.read_text().replace(old, new))

    def codes(self, level=None):
        return {item["code"] for item in checker.check(self.root, "demo") if level is None or item["level"] == level}

    def test_valid_and_read_only(self):
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}
        self.assertEqual(self.codes("error"), set())
        after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}
        self.assertEqual(before, after)
        self.assertIn("semantic-review", self.codes("not checked"))

    def test_main_missing_and_empty(self):
        (self.root / "demo技术方案.md").unlink()
        self.assertIn("artifact-missing-or-empty", self.codes("error"))
        self.write("demo技术方案.md", " \n\t")
        self.assertIn("artifact-missing-or-empty", self.codes("error"))

    def test_review_missing_empty_and_present(self):
        self.replace("评审版：关闭", "评审版：已生成")
        self.assertIn("artifact-missing-or-empty", self.codes("error"))
        self.write("demo技术方案-评审版.md", "\n")
        self.assertIn("artifact-missing-or-empty", self.codes("error"))
        self.write("demo技术方案-评审版.md", "# 评审\n决策。")
        self.assertEqual(self.codes("error"), set())

    def test_completed_conflict_and_resolved(self):
        self.replace("状态：进行中", "状态：已完成")
        self.assertIn("completed-with-pending", self.codes("error"))
        self.replace("| 待确认 |", "| 需修改 |")
        self.assertIn("completed-with-pending", self.codes("error"))
        self.replace("| 需修改 |", "| 通过 |")
        self.assertNotIn("completed-with-pending", self.codes("error"))

    def test_checkpoint_escaped_pipe_with_valid_row(self):
        self.replace("状态：进行中", "状态：已完成")
        self.replace("| Phase 5 | 交付 | 待确认 | 等用户 |", "| Phase 2 | 提纲 | 通过 | 已确认 |\n"
                     r"| Phase 5 | A\|B | 待确认 | 等用户核对 A\|B |")
        self.assertIn("completed-with-pending", self.codes("error"))
        self.assertNotIn("checkpoint-row-unrecognized", self.codes())
        self.replace("| 待确认 |", "| 通过 |")
        self.assertNotIn("completed-with-pending", self.codes("error"))

    def test_unrecognized_checkpoint_rows_reported_individually(self):
        self.replace("| Phase 5 | 交付 | 待确认 | 等用户 |", "| Phase 2 | 提纲 | 通过 | 已确认 |\n"
                     "| Phase 5 | 交付 | 未知状态 | 待核实 |\n"
                     "| Phase 5 | A|B | 待确认 | 等用户 |")
        findings = checker.check(self.root, "demo")
        rows = [item for item in findings if item["code"] == "checkpoint-row-unrecognized"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(item["level"] == "not checked" for item in rows))
        self.assertNotEqual(rows[0]["detail"], rows[1]["detail"])
        self.assertNotIn("checkpoint-unavailable", self.codes())

    def test_table_separator_escape_parity(self):
        self.assertEqual(checker.table_cells(r"| A\|B | C |"), [r"A\|B", "C"])
        self.assertEqual(checker.table_cells(r"| A\\|B | C |"), ["A" + "\\" * 2, "B", "C"])
        self.assertEqual(checker.table_cells(r"| A\\\|B | C |"), [r"A\\\|B", "C"])

    def test_legacy_is_not_checked(self):
        self.write("plan.md", "# 旧记录\n都已经做好了。")
        self.assertIn("unknown-state", self.codes("not checked"))
        self.assertIn("checkpoint-unavailable", self.codes("not checked"))
        self.assertEqual(self.codes("error"), set())

    def test_fenced_examples_are_ignored(self):
        self.write("plan.md", "````markdown\n## 任务元信息\n- 状态：已完成\n- 评审版：已生成\n```\n[错](#missing)\n## 空\n````\n")
        self.write("demo技术方案.md", "# 示例\n~~~markdown\n## 空\n[错](#missing)\n~~~\n`[错](#missing)`\n")
        self.assertEqual(self.codes("error"), set())
        self.assertNotIn("empty-section", self.codes())

    def test_mermaid_absent_empty_present_and_unclosed(self):
        self.replace("Mermaid 自检：不适用", "Mermaid 自检：已检查")
        self.assertIn("mermaid-absent", self.codes("error"))
        self.write("demo技术方案.md", "# 图\n```mermaid\n\n```\n")
        self.assertIn("mermaid-absent", self.codes("error"))
        self.write("demo技术方案.md", "# 图\n~~~mermaid\nflowchart TD\n A-->B\n~~~\n")
        self.assertNotIn("mermaid-absent", self.codes())
        self.write("demo技术方案.md", "# 图\n```mermaid\nflowchart TD\n A-->B\n")
        self.assertIn("mermaid-absent", self.codes())
        self.assertIn("unclosed-fence", self.codes("warning"))

    def test_anchor_targets(self):
        self.write("requirement.md", '# 需求\n正文\n## 重复\n正文\n## 重复\n正文\n<a id="contract"></a>\n')
        self.write("demo技术方案.md", "# 主\n[x](requirement.md#重复-1)\n[x](requirement.md#contract)\n[x](#%E4%B8%BB)\n[x](https://example.org/doc#no)\n")
        self.assertEqual(self.codes("error"), set())
        self.write("demo技术方案.md", "# 主\n[x](requirement.md#不存在)\n[x](absent.md#缺失)\n")
        self.assertIn("broken-anchor", self.codes("error"))

    def test_empty_and_placeholder_sections(self):
        self.write("demo技术方案.md", "# 方案\n## 空\n## 占位\nTODO\n## 实际\n正文\n")
        self.assertIn("empty-section", self.codes("warning"))
        self.write("demo技术方案.md", "# 方案\n## 代码\n```text\nTODO\n```\n")
        self.assertNotIn("empty-section", self.codes())

    def test_path_escape_and_symlink(self):
        for href in ["../other.md#x", "%2e%2e/other.md#x", "/tmp/other.md#x"]:
            with self.subTest(href=href):
                self.write("demo技术方案.md", f"# 主\n[x]({href})")
                with self.assertRaises(checker.InputError):
                    checker.check(self.root, "demo")
        outside = Path(self.temp.name) / "outside.md"
        outside.write_text("# 秘密")
        (self.root / "link.md").symlink_to(outside)
        self.write("demo技术方案.md", "[x](link.md#秘密)")
        with self.assertRaises(checker.InputError):
            checker.check(self.root, "demo")

    def test_bad_feature_and_task_dir(self):
        for feature in ["../demo", "/demo", "other", ".", ""]:
            with self.subTest(feature=feature), self.assertRaises(checker.InputError):
                checker.check(self.root, feature)
        with self.assertRaises(checker.InputError):
            checker.check(self.root / "missing", "missing")

    def test_exit_codes(self):
        args = ["--task-dir", str(self.root), "--feature", "demo"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(checker.main(args), 0)
            (self.root / "demo技术方案.md").unlink()
            self.assertEqual(checker.main(args), 1)
            self.assertEqual(checker.main(args[:-1] + ["other"]), 2)


if __name__ == "__main__":
    unittest.main()
