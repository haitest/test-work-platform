"""
详细报告生成模块

功能：将影响分析结果生成结构化的 Markdown 报告文件，
     包含完整接口路径、变更详情、风险评估等信息。
"""


def generate_md_report(report, output_path):
    """
    生成详细 Markdown 报告。

    参数:
        report: 分析报告 dict
        output_path: MD 文件输出路径

    返回:
        输出文件的绝对路径
    """
    lines = []

    # 标题
    service_name = report.get("service_name", "")
    title = "{}代码变更影响分析报告".format(service_name) if service_name else "代码变更影响分析报告"
    lines.append("# {}".format(title))
    lines.append("")
    lines.append("- **服务名称**: {}".format(service_name or "未指定"))
    lines.append("- **分析时间**: {}".format(report.get("analysis_time", "?")))
    lines.append("- **对比范围**: {} → {}".format(
        report.get("base_branch", "?"), report.get("current_branch", "?")))
    lines.append("- **变更文件**: {} 个（跳过非实质变更 {} 个）".format(
        report.get("total_changed_files", 0), report.get("trivial_skipped", 0)))
    lines.append("")

    # 统计概览
    interfaces = report.get("affected_interfaces", [])
    total_endpoints = sum(len(item.get("endpoints", [])) for item in interfaces)
    lines.append("## 统计概览")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("|---|---|")
    lines.append("| 受影响 Facade | {} 个 |".format(len(interfaces)))
    lines.append("| 涉及接口总数 | {} 个 |".format(total_endpoints))

    risk_counts = {"high": 0, "medium": 0, "low": 0, "manual": 0}
    for item in interfaces:
        risk_counts[item.get("risk", "manual")] = risk_counts.get(item.get("risk", "manual"), 0) + 1
    lines.append("| 高风险 | {} 个 |".format(risk_counts["high"]))
    lines.append("| 中风险 | {} 个 |".format(risk_counts["medium"]))
    lines.append("| 低风险 | {} 个 |".format(risk_counts["low"]))
    lines.append("| 需评估 | {} 个 |".format(risk_counts["manual"]))
    indirect = report.get("indirect_affected", [])
    if indirect:
        lines.append("| 间接影响（已降级低风险） | {} 个 Facade |".format(len(indirect)))
    lines.append("")

    # 受影响接口详情
    lines.append("## 受影响接口详情")
    lines.append("")

    for idx, item in enumerate(interfaces, 1):
        facade = item.get("facade", "?")
        risk = _risk_label(item.get("risk", "manual"))
        endpoints = item.get("endpoints", [])
        api_path = item.get("api_path", "")
        change_summaries = item.get("change_summaries", [])
        files = item.get("files", [])

        lines.append("### {}. {}（风险: {}）".format(idx, facade, risk))
        lines.append("")

        # 变更摘要
        if change_summaries:
            lines.append("**变更内容**:")
            lines.append("")
            for cs in change_summaries:
                lines.append("- {}".format(cs))
            lines.append("")

        # 完整接口路径列表
        if endpoints:
            endpoint_changes = item.get("endpoint_changes") or {}
            has_changes = any(endpoint_changes.get(ep) for ep in endpoints)
            lines.append("**涉及接口（{} 个）**:".format(len(endpoints)))
            lines.append("")
            if has_changes:
                lines.append("| # | 接口路径 | 改动点 |")
                lines.append("|---|---|---|")
                for ep_idx, ep in enumerate(endpoints, 1):
                    changes = endpoint_changes.get(ep, [])
                    change_str = "；".join(changes) if changes else "-"
                    lines.append("| {} | `{}` | {} |".format(ep_idx, ep, change_str))
            else:
                lines.append("| # | 接口路径 |")
                lines.append("|---|---|")
                for ep_idx, ep in enumerate(endpoints, 1):
                    lines.append("| {} | `{}` |".format(ep_idx, ep))
            lines.append("")
        elif api_path:
            lines.append("**接口路径**: `{}`".format(api_path))
            lines.append("")

        # 关联变更文件
        if files:
            unique_files = list(dict.fromkeys(files))
            lines.append("**关联变更文件**:")
            lines.append("")
            for f in unique_files:
                short_name = f.split("/")[-1] if "/" in f else f
                lines.append("- {}".format(short_name))
            lines.append("")

        lines.append("---")
        lines.append("")

    # 间接影响（降级）清单
    if indirect:
        lines.append("## 间接影响（低风险，引用变更类但未直接调用变更方法）")
        lines.append("")
        lines.append("> 以下 Facade 引用了变更类，但其方法体未直接调用本次变更的方法，")
        lines.append("> 已按方法级二次确认降级为间接影响，不计入受影响接口统计。如存在经中间类转调的链路，请人工复核。")
        lines.append("")

        for idx, item in enumerate(indirect, 1):
            facade = item.get("facade", "?")
            lines.append("### {}. {}".format(idx, facade))
            lines.append("")
            for reason in item.get("reasons", []):
                lines.append("- {}".format(reason))
            lines.append("")
            unique_files = list(dict.fromkeys(item.get("files", [])))
            if unique_files:
                lines.append("关联变更文件: {}".format(
                    "、".join(f.split("/")[-1] for f in unique_files)))
                lines.append("")

        lines.append("---")
        lines.append("")

    # 变更文件清单
    changed_files = report.get("changed_files", [])
    if changed_files:
        lines.append("## 变更文件清单")
        lines.append("")
        lines.append("| 状态 | 文件 | 层级 |")
        lines.append("|---|---|---|")
        for f in changed_files:
            status_label = {"A": "新增", "M": "修改", "D": "删除"}.get(
                f.get("status", ""), f.get("status", ""))
            file_name = f.get("file", "")
            layer = f.get("layer", "?")
            lines.append("| {} | {} | {} |".format(status_label, file_name, layer))
        lines.append("")

    # 场景用例覆盖分析
    coverage = report.get("coverage")
    if coverage and coverage.get("enabled"):
        lines.append("## 场景用例覆盖分析（MeterSphere）")
        lines.append("")
        lines.append("> 判定口径：仅当前项目的场景用例引用计为已覆盖；仅被外部项目场景引用的标记为外部覆盖。")
        lines.append("")
        lines.append("- **总端点数**: {}".format(coverage.get("total_endpoints", 0)))
        lines.append("- **已覆盖**: {}".format(coverage.get("covered_endpoints", 0)))
        lines.append("- **外部覆盖**: {}".format(coverage.get("external_only_endpoints", 0)))
        lines.append("- **未覆盖**: {}".format(coverage.get("uncovered_endpoints", 0)))
        lines.append("- **覆盖率**: {}".format(coverage.get("coverage_rate", "0%")))
        lines.append("")

        details = coverage.get("details", [])
        covered = [d for d in details if d.get("covered")]
        external_only = [d for d in details if d.get("external_only")]
        uncovered = [d for d in details if not d.get("covered") and not d.get("external_only")]

        if uncovered:
            lines.append("### 未覆盖端点（建议补充场景用例）")
            lines.append("")
            lines.append("| # | Facade | 接口路径 | 说明 |")
            lines.append("|---|---|---|---|")
            for idx, d in enumerate(uncovered, 1):
                note = d.get("note", "") or "已匹配到 API 定义但无场景用例引用"
                matched = d.get("matched", False)
                if not matched:
                    note = "未在 MS 中找到对应 API 定义"
                lines.append("| {} | {} | `{}` | {} |".format(
                    idx, d.get("facade", "?"), d.get("endpoint", ""), note))
            lines.append("")

        if external_only:
            lines.append("### 外部覆盖端点（仅外部项目有场景引用，建议本项目补充用例）")
            lines.append("")
            for d in external_only:
                lines.append("- **{}** `{}`".format(d.get("facade", "?"), d.get("endpoint", "")))
                lines.extend(_scenario_group_lines(d))
                lines.append("")

        if covered:
            lines.append("### 已覆盖端点及关联场景")
            lines.append("")
            for d in covered:
                lines.append("- **{}** `{}`".format(d.get("facade", "?"), d.get("endpoint", "")))
                lines.extend(_scenario_group_lines(d))
                lines.append("")

    # 后续操作建议
    lines.append("## 后续操作建议")
    lines.append("")
    if interfaces:
        lines.append("1. 使用 QoderWork 的 `code-change-test-impact` Skill 对受影响接口做深度分析")
        lines.append("2. 使用 `MS-single-interface-scenarios-V2` Skill 生成/维护 MeterSphere 场景用例")
        lines.append("3. 重点关注高风险接口的回归测试")
        if coverage and coverage.get("enabled") and coverage.get("uncovered_endpoints", 0) > 0:
            lines.append("4. 本次变更共有 {} 个端点无场景用例覆盖，建议优先补充".format(
                coverage.get("uncovered_endpoints", 0)))
        if coverage and coverage.get("enabled") and coverage.get("external_only_endpoints", 0) > 0:
            lines.append("{}. 另有 {} 个端点仅外部项目有场景引用（外部覆盖），本项目暂无用例，建议评估补充".format(
                5 if coverage.get("uncovered_endpoints", 0) > 0 else 4,
                coverage.get("external_only_endpoints", 0)))
    else:
        lines.append("本次变更未识别到受影响的 Facade 接口，建议：")
        lines.append("1. 确认变更范围是否确实不涉及对外接口（如纯内部逻辑、配置、脚本等）")
        lines.append("2. 如有需要，可使用 QoderWork 的 `code-change-test-impact` Skill 对变更文件做人工复核")
    lines.append("")

    # 写入文件
    content = "\n".join(lines)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)

    return output_path


def _risk_label(risk):
    """风险等级转中文标签"""
    labels = {
        "high": "高",
        "medium": "中",
        "low": "低",
        "manual": "需评估",
    }
    return labels.get(risk, risk)


def _scenario_group_lines(detail):
    """按项目分组渲染场景用例编号（当前项目在前，外部项目带项目名）"""
    lines = []
    for g in detail.get("scenarios_by_project") or []:
        nums = "、".join(str(n) for n in g.get("nums", []) if n != "")
        if len(nums) > 300:
            nums = nums[:300] + " ..."
        if g.get("is_current"):
            lines.append("  - 当前项目（{} 条）: {}".format(g.get("count", 0), nums))
        else:
            lines.append("  - {}（{} 条）: {}".format(
                g.get("project", "未知项目"), g.get("count", 0), nums))
    return lines
