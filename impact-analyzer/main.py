"""
代码变更影响分析工具 - 入口脚本

功能：分析 Git PR 中的代码变更，追踪受影响的 Facade 接口，
     通过钉钉推送变更详情和影响接口清单。

安全边界：全流程只读，不修改代码仓库，不操作 MeterSphere。

后续动作（由人工在本地完成）：
  - 收到钉钉通知后，使用 QoderWork Skill 深度分析受影响接口
  - 在 MeterSphere 中维护或新增场景用例
"""

import argparse
import fnmatch
import json
import sys
import os
from datetime import datetime
from pathlib import Path

from analyzer.git_diff import get_changed_java_files, get_file_diff, is_trivial_change, extract_changed_method_names
from analyzer.classifier import classify_file
from analyzer.tracer import build_reverse_index, trace_to_facades
from analyzer.risk_assessor import assess_risk
from analyzer.diff_summarizer import summarize_change, extract_change_points
from notify.dingtalk import send_dingtalk_notification
from notify.report_generator import generate_md_report
from metersphere.coverage import analyze_coverage


def parse_args():
    parser = argparse.ArgumentParser(description="代码变更影响分析工具")
    parser.add_argument("--base-branch", required=True, help="基准分支（PR 目标分支）")
    parser.add_argument("--current-branch", required=True, help="当前分支（PR 源分支）")
    parser.add_argument("--project-root", default=".", help="业务代码仓库根目录")
    parser.add_argument("--dingtalk-webhook", default=None, help="钉钉机器人 Webhook URL（可选）")
    parser.add_argument("--dingtalk-keyword", default=None, help="钉钉机器人关键词（若开启关键词校验，需确保出现在消息中）")
    parser.add_argument("--output", default="impact-report.json", help="JSON 报告输出路径")
    parser.add_argument("--report-md", default="impact-report.md", help="MD 详细报告输出路径")
    parser.add_argument("--report-url", default="", help="MD 报告的下载链接（用于钉钉通知）")
    parser.add_argument("--service-name", default=None, help="服务/项目名称（用于通知标题），默认从项目根目录名自动推断")
    parser.add_argument("--ms-config", default="config/ms-mapping.json", help="MeterSphere 配置文件路径（可选）")
    parser.add_argument("--enable-ms-coverage", action="store_true", help="是否启用 MeterSphere 场景用例覆盖分析（默认关闭）")
    parser.add_argument("--trigger-branch", default="release",
                        help="触发分支过滤：仅当当前提交属于该分支时才执行分析（默认 release，云效流水线合并到 release 时触发）；支持通配符如 release*")
    return parser.parse_args()


def _check_trigger_branch(project_root, trigger_branch):
    """
    校验当前提交是否属于触发分支（兜底防护）。

    通过 git branch -a --contains HEAD 反查当前提交所属的分支列表，
    与 trigger_branch 做通配符匹配。查不到分支信息时默认放行（宁可多发不漏发）。

    返回: (should_run: bool, matched_branch: str or None)
    """
    if not trigger_branch:
        return True, None

    try:
        from analyzer.git_diff import run_git_command
        output = run_git_command(project_root, ["branch", "-a", "--contains", "HEAD"])
        if not output or not output.strip():
            # 查不到分支信息，默认放行
            print("  [触发分支] 无法获取分支信息，默认放行继续分析。")
            return True, None

        branches = []
        for line in output.strip().splitlines():
            branch = line.strip().lstrip("* ").strip()
            # 去掉 remotes/origin/ 前缀便于匹配
            if branch.startswith("remotes/origin/"):
                branch = branch[len("remotes/origin/"):]
            elif branch.startswith("remotes/"):
                branch = branch.split("/", 2)[-1]
            if branch:
                branches.append(branch)

        for branch in branches:
            if fnmatch.fnmatch(branch, trigger_branch):
                print("  [触发分支] 当前提交属于分支 '{}'，匹配触发模式 '{}'，继续分析。".format(branch, trigger_branch))
                return True, branch

        print("  [触发分支] 当前提交所属分支 {} 均不匹配触发模式 '{}'，跳过分析。".format(
            branches, trigger_branch))
        return False, None

    except Exception as e:
        # 校验异常时默认放行
        print("  [触发分支] 分支校验异常: {}，默认放行继续分析。".format(e))
        return True, None


def run_analysis(base_branch, current_branch, project_root):
    """执行影响分析主流程"""

    # 1. 获取变更的 Java 文件
    print("[1/4] 获取变更文件...")
    changed_files = get_changed_java_files(project_root, base_branch, current_branch)
    if not changed_files:
        print("  无 Java 文件变更，跳过分析。")
        return None
    print(f"  发现 {len(changed_files)} 个 Java 文件变更")

    # 2. 构建反向依赖索引
    print("[2/4] 构建依赖索引...")
    reverse_index, facade_paths, facade_endpoints, param_endpoint_map, facade_called_methods = build_reverse_index(project_root)
    print(f"  索引完成：{len(facade_paths)} 个 Facade，{len(reverse_index)} 个被依赖类")

    # 3. 逐文件分类 + 追踪
    print("[3/4] 分析变更影响...")
    results = []
    skipped_trivial = 0
    file_details = []

    for status, file_path in changed_files:
        diff_content = get_file_diff(project_root, base_branch, current_branch, file_path)

        if is_trivial_change(diff_content):
            skipped_trivial += 1
            continue

        layer, strategy = classify_file(file_path)

        # 跳过测试文件（不影响生产接口）
        if strategy == "skip":
            skipped_trivial += 1
            continue

        # 记录变更文件详情（用于钉钉通知）
        file_details.append({
            "file": file_path,
            "status": status,
            "layer": layer,
        })

        # 方法级精确追踪：提取当前变更涉及的方法名
        # 删除文件时无法/无需解析，保留 None 以输出该 Facade 全部 endpoint
        changed_methods = None
        if status != "D":
            current_file_path = Path(project_root) / file_path
            current_file_content = ""
            if current_file_path.exists():
                try:
                    current_file_content = current_file_path.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    current_file_content = ""
            changed_methods = extract_changed_method_names(diff_content, current_file_content)

        # 追踪到受影响的 Facade
        affected = trace_to_facades(
            file_path=file_path,
            layer=layer,
            strategy=strategy,
            reverse_index=reverse_index,
            facade_paths=facade_paths,
            project_root=project_root,
            facade_endpoints=facade_endpoints,
            param_endpoint_map=param_endpoint_map,
            changed_methods=changed_methods,
            facade_called_methods=facade_called_methods,
        )

        for item in affected:
            # 间接影响（引用变更类但未直接调用变更方法）强制低风险
            item["risk"] = "low" if item.get("indirect_only") else assess_risk(layer, diff_content)
            item["file"] = file_path
            item["change_status"] = status
            item["layer"] = layer
            item["change_summary"] = summarize_change(diff_content, file_path, layer)
            item["change_points"] = extract_change_points(
                diff_content, file_path, layer, changed_methods)

        results.extend(affected)

    if skipped_trivial > 0:
        print(f"  跳过 {skipped_trivial} 个非实质性变更（纯注释/格式/import）")

    # 4. 去重合并
    print("[4/4] 合并分析结果...")
    merged, indirect = merge_results(results)
    print(f"  受影响接口：{len(merged)} 个 Facade（另有 {len(indirect)} 个间接影响 Facade，已降级）")

    return {
        "analysis_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_branch": base_branch,
        "current_branch": current_branch,
        "total_changed_files": len(changed_files),
        "trivial_skipped": skipped_trivial,
        "changed_files": file_details,
        "affected_interfaces": merged,
        "indirect_affected": indirect,
    }


def merge_results(results):
    """按 Facade 去重合并，聚合影响来源。

    返回: (merged_direct, merged_indirect)
        merged_direct: 直接受影响的 Facade 列表
        merged_indirect: 间接影响（引用变更类但未直接调用变更方法）的 Facade 列表
    """
    direct_items = [r for r in results if not r.get("indirect_only")]
    indirect_items = [r for r in results if r.get("indirect_only")]
    return _merge_items(direct_items), _merge_items(indirect_items)


def _merge_items(items):
    """按 Facade 去重合并，聚合影响来源"""
    facade_map = {}
    for item in items:
        facade = item["facade"]
        if facade not in facade_map:
            facade_map[facade] = {
                "facade": facade,
                "api_path": item.get("api_path", ""),
                "endpoints": [],
                "endpoint_changes": {},   # {endpoint: [change_point_str, ...]}
                "risk": item["risk"],
                "reasons": [],
                "files": [],
                "change_summaries": [],
                "change_points": [],      # Facade 级改动点（聚合）
            }
        entry = facade_map[facade]
        entry["reasons"].append(item["reason"])
        entry["files"].append(item["file"])
        # 聚合变更摘要（去重）
        summary = item.get("change_summary", "")
        if summary and summary not in entry["change_summaries"]:
            entry["change_summaries"].append(summary)
        # 聚合改动点（Facade 级去重）
        for cp in item.get("change_points", []):
            if cp and cp not in entry["change_points"]:
                entry["change_points"].append(cp)
        # 聚合 endpoints（去重）并归属改动点
        for ep in item.get("endpoints", []):
            if ep not in entry["endpoints"]:
                entry["endpoints"].append(ep)
            # 将当前文件的改动点挂到该接口
            for cp in item.get("change_points", []):
                if cp:
                    ep_points = entry["endpoint_changes"].setdefault(ep, [])
                    if cp not in ep_points:
                        ep_points.append(cp)
        # api_path 取更精确的（更长的路径）
        new_path = item.get("api_path", "")
        if len(new_path) > len(entry["api_path"]):
            entry["api_path"] = new_path
        if risk_priority(item["risk"]) > risk_priority(entry["risk"]):
            entry["risk"] = item["risk"]

    sorted_results = sorted(facade_map.values(), key=lambda x: risk_priority(x["risk"]), reverse=True)
    return sorted_results


def risk_priority(risk):
    """风险等级排序权重"""
    return {"high": 3, "medium": 2, "low": 1, "manual": 0}.get(risk, 0)


def main():
    args = parse_args()

    print("=" * 60)
    print("代码变更影响分析工具")
    print("基准分支: {}".format(args.base_branch))
    print("当前分支: {}".format(args.current_branch))
    print("项目路径: {}".format(os.path.abspath(args.project_root)))
    print("=" * 60)

    # 触发分支校验（兜底防护：确保只在指定分支的合并事件上执行分析）
    should_run, matched_branch = _check_trigger_branch(args.project_root, args.trigger_branch)
    if not should_run:
        print("\n当前提交不属于触发分支 '{}'，跳过分析。".format(args.trigger_branch))
        sys.exit(0)

    # 执行分析
    report = run_analysis(args.base_branch, args.current_branch, args.project_root)

    if report is None:
        print("\n无实质性 Java 代码变更，无需通知。")
        sys.exit(0)

    # 推断服务名并写入报告
    service_name = args.service_name or os.path.basename(os.path.abspath(args.project_root))
    report["service_name"] = service_name

    # 可选：MeterSphere 场景用例覆盖分析（结果只写入产出物，不进钉钉通知）
    if args.enable_ms_coverage:
        print("\n[MS] 启用 MeterSphere 覆盖分析...")
        try:
            ms_config_path = args.ms_config
            if os.path.isabs(ms_config_path):
                full_ms_config_path = ms_config_path
            else:
                full_ms_config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ms_config_path)

            if os.path.exists(full_ms_config_path):
                with open(full_ms_config_path, "r", encoding="utf-8") as f:
                    ms_config = json.load(f)
                analyze_coverage(report, ms_config)
            else:
                report["coverage"] = {
                    "enabled": False,
                    "note": "MS 配置文件不存在: {}".format(full_ms_config_path),
                }
                print("  [MS] 配置文件不存在，跳过覆盖分析。")
        except Exception as e:
            report["coverage"] = {
                "enabled": False,
                "note": "覆盖分析异常: {}".format(e),
            }
            print("  [MS] 覆盖分析异常: {}".format(e))

    # 输出 JSON 报告
    output_path = args.output
    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nJSON 报告已输出: {output_path}")

    # 生成 MD 详细报告
    md_path = args.report_md
    os.makedirs(os.path.dirname(md_path) if os.path.dirname(md_path) else ".", exist_ok=True)
    generate_md_report(report, md_path)
    print(f"MD 详细报告已输出: {md_path}")

    # 钉钉通知（精简摘要）：无实际受影响端点时不发送通知
    affected_interfaces = report.get("affected_interfaces", [])
    total_endpoints = sum(len(item.get("endpoints", [])) for item in affected_interfaces)
    if not affected_interfaces or total_endpoints == 0:
        print("\n未识别到受影响的接口（涉及 0 个端点），跳过钉钉通知。")
    elif args.dingtalk_webhook:
        print("\n发送钉钉通知...")
        success = send_dingtalk_notification(report, args.dingtalk_webhook, args.report_url, service_name, args.dingtalk_keyword)
        if success:
            print("  钉钉通知发送成功。")
        else:
            print("  [警告] 钉钉通知发送失败，请检查 Webhook URL。")
    else:
        print("\n未配置钉钉 Webhook，跳过通知。")

    print("\n分析完成。")


if __name__ == "__main__":
    main()
