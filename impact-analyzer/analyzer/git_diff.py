"""
Git diff 解析模块

功能：获取变更文件列表、获取单文件 diff、判断是否为非实质性变更。
安全：仅执行 git diff/log 只读命令，不执行任何写操作。
"""

import subprocess
import re


def run_git_command(project_root, args):
    """执行 git 只读命令，返回 stdout"""
    cmd = ["git"] + args
    try:
        result = subprocess.run(
            cmd,
            cwd=project_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            print(f"  [警告] git 命令失败: {' '.join(cmd)}")
            print(f"         stderr: {result.stderr.strip()}")
            return ""
        return result.stdout
    except subprocess.TimeoutExpired:
        print(f"  [警告] git 命令超时: {' '.join(cmd)}")
        return ""
    except Exception as e:
        print(f"  [警告] git 命令异常: {e}")
        return ""


def get_changed_java_files(project_root, base_branch, current_branch):
    """
    获取两个分支之间变更的 Java 文件列表。

    返回: [(status, file_path), ...] 其中 status 为 A/M/D
    """
    output = run_git_command(
        project_root,
        ["diff", "--name-status", f"{base_branch}...{current_branch}", "--", "*.java"],
    )

    if not output.strip():
        # 尝试两点语法（兼容某些 git 版本）
        output = run_git_command(
            project_root,
            ["diff", "--name-status", f"{base_branch}..{current_branch}", "--", "*.java"],
        )

    files = []
    for line in output.strip().split("\n"):
        if not line.strip():
            continue
        parts = line.split("\t", 1)
        if len(parts) == 2:
            status = parts[0].strip()[0]  # R100 → R, 取首字母
            file_path = parts[1].strip()
            files.append((status, file_path))

    return files


def get_file_diff(project_root, base_branch, current_branch, file_path):
    """获取单个文件的 diff 内容"""
    output = run_git_command(
        project_root,
        ["diff", f"{base_branch}...{current_branch}", "--", file_path],
    )
    if not output.strip():
        output = run_git_command(
            project_root,
            ["diff", f"{base_branch}..{current_branch}", "--", file_path],
        )
    return output


def is_trivial_change(diff_content):
    """
    判断 diff 是否为非实质性变更。

    非实质性变更包括：
    - 纯注释变更（// 或 /* */ 或 * 开头的行）
    - 纯 import 语句增删
    - 纯空行/格式变更
    - 纯 @Override 等无意义注解

    返回 True 表示可以跳过。
    """
    if not diff_content.strip():
        return True

    # 提取实际变更行（+ 或 - 开头，排除 +++ 和 ---）
    changed_lines = []
    for line in diff_content.split("\n"):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+") or line.startswith("-"):
            content = line[1:].strip()
            changed_lines.append(content)

    if not changed_lines:
        return True

    # 逐行判断是否全部为"非实质性"
    for content in changed_lines:
        if not content:
            continue  # 空行
        if content.startswith("//"):
            continue  # 单行注释
        if content.startswith("*") or content.startswith("/*") or content.startswith("*/"):
            continue  # 多行注释
        if content.startswith("import "):
            continue  # import 语句
        if content in ("@Override", "@Deprecated", "{", "}", ""):
            continue  # 无意义注解或括号
        # 发现实质性变更
        return False

    return True


def extract_changed_method_names(diff_content, current_file_content=None):
    """
    从 diff 中提取发生变更的方法名，实现方法级精确追踪。

    策略：
    1. 直接从 diff 的 +/- 行中抓取方法声明（方法重命名/签名变更）。
    2. 若提供当前版本文件内容，则解析 diff hunk 行号，将变更行映射到所属方法体。

    参数:
        diff_content: git diff 文本
        current_file_content: 当前版本文件完整内容（可选），用于行号映射

    返回:
        set(str): 变更涉及的方法名集合；空集合表示未能识别出具体方法
    """
    changed_methods = set()
    if not diff_content:
        return changed_methods

    # 1. 方法声明模式：public ReturnType methodName(...) 或 ReturnType methodName(...)
    # 接口方法可能没有 public 修饰符，故将访问修饰符设为可选
    declaration_pattern = re.compile(
        r'(?:public|private|protected)?\s*'
        r'(?:static\s+)?'
        r'\S+?(?:<[^>]*>)?\s+'
        r'(\w+)\s*\('
    )

    for line in diff_content.split("\n"):
        if not line.startswith("+") and not line.startswith("-"):
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        content = line[1:]
        for match in declaration_pattern.finditer(content):
            changed_methods.add(match.group(1))

    # 2. 行号映射：需要当前版本文件内容
    if current_file_content:
        method_ranges = _parse_method_ranges(current_file_content)
        changed_lines = _parse_changed_line_numbers(diff_content, version="current")
        for line_no in changed_lines:
            for method_name, start, end in method_ranges:
                if start <= line_no <= end:
                    changed_methods.add(method_name)
                    break

    return changed_methods


def _parse_method_ranges(file_content):
    """
    解析 Java 文件，返回 [(method_name, start_line, end_line), ...]。

    基于大括号匹配确定方法体范围，适用于常规类结构。
    """
    lines = file_content.split("\n")
    methods = []
    current_method = None
    current_method_start = None
    brace_depth = 0
    in_method = False

    method_decl_pattern = re.compile(
        r'^(?:public|private|protected)?\s*'
        r'(?:static\s+)?'
        r'\S+?(?:<[^>]*>)?\s+'
        r'(\w+)\s*\('
    )

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()

        if not in_method:
            match = method_decl_pattern.match(stripped)
            if match:
                current_method = match.group(1)
                current_method_start = i
                in_method = True
                brace_depth = 0

        if in_method:
            for ch in line:
                if ch == '{':
                    brace_depth += 1
                elif ch == '}':
                    brace_depth -= 1
                    if brace_depth == 0:
                        methods.append((current_method, current_method_start, i))
                        in_method = False
                        current_method = None
                        current_method_start = None
                        break

    return methods


def _parse_changed_line_numbers(diff_content, version="current"):
    """
    解析 unified diff，返回指定版本中发生变更的行号集合。

    version: "current" 取 + 侧行号，"base" 取 - 侧行号
    """
    changed_lines = set()
    lines = diff_content.split("\n")
    current_line = 0
    base_line = 0
    hunk_header_pattern = re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')

    for line in lines:
        if line.startswith("@@"):
            match = hunk_header_pattern.match(line)
            if match:
                base_line = int(match.group(1))
                current_line = int(match.group(3))
            continue

        if line.startswith("+"):
            if version == "current":
                changed_lines.add(current_line)
            current_line += 1
        elif line.startswith("-"):
            if version == "base":
                changed_lines.add(base_line)
            base_line += 1
        elif line.startswith("\\"):
            # "\ No newline at end of file" 不推进行号
            pass
        else:
            # 上下文行同时推进两侧行号
            current_line += 1
            base_line += 1

    return changed_lines
