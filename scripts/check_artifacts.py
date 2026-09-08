#!/usr/bin/env python3
"""只读检查固定任务记录及 Markdown 结构；不验证业务或用户确认。"""
import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


class InputError(ValueError):
    pass


def safe_path(root, name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise InputError(f"拒绝越界路径：{name}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise InputError(f"拒绝越界符号链接：{name}")
    return resolved


def markdown(text):
    """保留行号；围栏正文不参与标题、记录或链接识别。"""
    visible, diagrams = [], 0
    fence = None
    diagram_body = []
    for line in text.splitlines():
        if fence:
            char, size, mermaid = fence
            if re.fullmatch(r" {0,3}" + re.escape(char) + "{" + str(size) + r",}\s*", line):
                if mermaid and any(part.strip() for part in diagram_body):
                    diagrams += 1
                fence = None
            elif mermaid:
                diagram_body.append(line)
            visible.append("")
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            fence = (match[1][0], len(match[1]), match[2].strip().lower() == "mermaid")
            diagram_body = []
            visible.append("")
        else:
            visible.append(line)
    return visible, diagrams, fence is not None


def heading(line):
    match = re.match(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
    return (len(match[1]), match[2]) if match else None


def anchors(lines):
    result, counts = set(), {}
    for line in lines:
        result.update(re.findall(r'<a\s+(?:id|name)=["\']([^"\']+)["\']\s*>', line))
        item = heading(line)
        if item:
            slug = re.sub(r"[^\w\-\s]", "", item[1].lower()).replace(" ", "-")
            count = counts.get(slug, 0)
            counts[slug] = count + 1
            result.add(f"{slug}-{count}" if count else slug)
    return result


def section(lines, title):
    active, level = False, 0
    for number, line in enumerate(lines, 1):
        item = heading(line)
        if item:
            if active and item[0] <= level:
                return
            if item[1] == title:
                active, level = True, item[0]
                continue
        if active:
            yield number, line


def table_cells(line):
    """仅未转义的竖线分列；偶数个连续反斜杠不转义分隔符。"""
    cells, start, backslashes = [], 0, 0
    for index, char in enumerate(line):
        if char == "|" and backslashes % 2 == 0:
            cells.append(line[start:index].strip())
            start = index + 1
        backslashes = backslashes + 1 if char == "\\" else 0
    cells.append(line[start:].strip())
    if cells and not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    return cells


def check(task_dir, feature):
    if not feature or feature in {".", ".."} or any(c in feature for c in "/\\"):
        raise InputError("feature 必须是单个目录名")
    root = Path(task_dir).resolve()
    if not root.is_dir() or root.name != feature:
        raise InputError("task-dir 必须是存在的任务目录，且目录名与 feature 一致")
    findings, cache = [], {}

    def report(level, code, path, detail):
        findings.append(dict(level=level, code=code, path=path, detail=detail))

    def load(name, required=False):
        path = safe_path(root, name)
        if name not in cache:
            if not path.exists():
                cache[name] = None
            elif not path.is_file():
                raise InputError(f"不是普通文件：{name}")
            else:
                cache[name] = path.read_text(encoding="utf-8")
        text = cache[name]
        if required and (text is None or not text.strip()):
            report("error", "artifact-missing-or-empty", name, "声称生成/交付的产物不存在或为空")
        return text

    plan = load("plan.md")
    lines = markdown(plan or "")[0]
    metadata = {}
    for number, line in section(lines, "任务元信息"):
        match = re.fullmatch(r"\s*-\s*(状态|主方案|评审版|Mermaid 自检)[：:]\s*(.*?)\s*", line)
        if match:
            if match[1] in metadata:
                report("error", "duplicate-state", "plan.md", f"第 {number} 行重复字段：{match[1]}")
            metadata[match[1]] = match[2]
    allowed = {"状态": {"进行中", "已完成"}, "主方案": {"未生成", "已生成", "已交付"},
               "评审版": {"未生成", "已生成", "关闭"}, "Mermaid 自检": {"未执行", "已检查", "不适用"}}
    for key, values in allowed.items():
        if metadata.get(key) not in values:
            report("not checked", "unknown-state", "plan.md", f"{key}缺失或旧格式，未推断其状态")

    checkpoints = []
    for number, line in section(lines, "进度与 checkpoint"):
        if not line.lstrip().startswith("|"):
            continue
        cells = table_cells(line)
        if (len(cells) == 4 and cells[:3] == ["节点", "确认项", "状态"]
                or cells and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)):
            continue
        if len(cells) == 4 and cells[2] in {"待确认", "通过", "需修改", "不适用"}:
            checkpoints.append(cells)
        else:
            report("not checked", "checkpoint-row-unrecognized", "plan.md", f"第 {number} 行 checkpoint 数据格式或状态未识别，未推断其结论")
    if not checkpoints:
        report("not checked", "checkpoint-unavailable", "plan.md", "缺少可识别的 checkpoint 行；不能推断用户已确认")
    if metadata.get("状态") == "已完成" and any(row[2] in {"待确认", "需修改"} for row in checkpoints):
        report("error", "completed-with-pending", "plan.md", "任务已完成，但 checkpoint 仍待确认或需修改")

    main = f"{feature}技术方案.md"
    review = f"{feature}技术方案-评审版.md"
    load(main, metadata.get("主方案") in {"已生成", "已交付"} or metadata.get("状态") == "已完成")
    load(review, metadata.get("评审版") == "已生成")
    if metadata.get("Mermaid 自检") == "已检查" and not markdown(cache.get(main) or "")[1]:
        report("error", "mermaid-absent", main, "声称 Mermaid 已检查，但主方案无完整非空 mermaid 围栏")
    report("not checked", "semantic-review", "", "未验证业务正确性、Mermaid 语法/渲染、独立审查、用户确认或交付事实")

    # 仅扫描明确的四个任务文档；链接目标只读取，不递归遍历。
    for name in ["requirement.md", "plan.md", main, review]:
        text = load(name)
        if text is None:
            continue
        visible, _, unclosed = markdown(text)
        if unclosed:
            report("warning", "unclosed-fence", name, "存在未闭合围栏，围栏内结构未检查")
        headers = [(i, heading(line)) for i, line in enumerate(visible) if heading(line)]
        for pos, (start, item) in enumerate(headers):
            end = headers[pos + 1][0] if pos + 1 < len(headers) else len(visible)
            # 有子章节的容器标题不要求直接正文。
            if pos + 1 < len(headers) and headers[pos + 1][1][0] > item[0]:
                continue
            body = text.splitlines()[start + 1:end]
            meaningful = [line.strip() for line in body if line.strip()]
            if not meaningful or all(re.fullmatch(r"(?:[-*]\s*)?(?:TODO|TBD|待补充|待完善|占位|\.\.\.|…)(?:[。.!！])?", line, re.I) for line in meaningful):
                report("warning", "empty-section", name, f"第 {start + 1} 行章节为空或仅含固定占位词：{item[1]}")
        for number, line in enumerate(visible, 1):
            # 行内代码中的示例链接同样不检查。
            line = re.sub(r"(`+).*?\1", "", line)
            for match in re.finditer(r"(?<!!)\[[^\]\n]*\]\(([^\s()]*)\)", line):
                href = match[1]
                url = urlsplit(href)
                if url.scheme or url.netloc or "#" not in href:
                    continue
                target = unquote(url.path)
                if url.query or (target and Path(target).suffix.lower() != ".md"):
                    report("not checked", "unsupported-link", name, f"第 {number} 行不支持的链接：{href}")
                    continue
                target = str(Path(name).parent / target) if target else name
                target_text = load(target)
                fragment = unquote(url.fragment)
                if target_text is None or fragment not in anchors(markdown(target_text)[0]):
                    report("error", "broken-anchor", name, f"第 {number} 行锚点目标不存在：{href}")
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-dir", required=True, help="任务目录，不是 tasks 父目录")
    parser.add_argument("--feature", required=True, help="与任务目录名相同的 feature")
    args = parser.parse_args(argv)
    try:
        findings = check(args.task_dir, args.feature)
    except (InputError, OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"findings": findings}, ensure_ascii=False, indent=2))
    return 1 if any(item["level"] == "error" for item in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
