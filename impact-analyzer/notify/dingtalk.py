"""
钉钉通知模块

功能：发送精简统计摘要卡片，详细变更报告通过构建物下载链接查看。
依赖：仅使用 Python 标准库（urllib），无需 pip 安装任何第三方包。
"""

import json

try:
    from urllib.request import urlopen, Request
    from urllib.error import URLError, HTTPError
except ImportError:
    from urllib2 import urlopen, Request, URLError, HTTPError


def send_dingtalk_notification(report, webhook_url, report_url="", service_name="", keyword=None):
    """
    发送钉钉通知：仅发送精简统计摘要卡片。
    详细变更报告通过构建物下载链接查看。

    参数:
        keyword: 钉钉机器人关键词（若开启关键词校验，会强制出现在标题和正文里）

    返回:
        True 发送成功 / False 发送失败
    """
    summary_text = _format_summary(report, report_url, service_name, keyword)
    title = "{}代码变更影响分析".format(service_name) if service_name else "代码变更影响分析"
    if keyword and keyword not in title:
        title = "{} {}".format(keyword, title)
    return _send_markdown(webhook_url, title, summary_text)


def _send_markdown(webhook_url, title, text):
    """发送单条 markdown 消息"""
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": text,
        },
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            webhook_url,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        resp = urlopen(req, timeout=10)
        result = json.loads(resp.read().decode("utf-8"))
        if result.get("errcode") == 0:
            return True
        else:
            print("  [钉钉] 返回错误: {}".format(result))
            return False
    except Exception as e:
        print("  [钉钉] 发送异常: {}".format(e))
        return False


def _format_summary(report, report_url="", service_name="", keyword=None):
    """第一条消息：精简统计摘要"""
    lines = []

    # 若配置了钉钉机器人关键词，确保出现在正文最前面
    if keyword:
        lines.append("**{}**".format(keyword))
        lines.append("")

    title = "{}代码变更影响分析".format(service_name) if service_name else "代码变更影响分析"
    lines.append("## {}".format(title))
    lines.append("")

    interfaces = report.get("affected_interfaces", [])
    total_files = report.get("total_changed_files", 0)

    risk_counts = {"high": 0, "medium": 0, "low": 0, "manual": 0}
    total_endpoints = 0
    for item in interfaces:
        risk = item.get("risk", "manual")
        risk_counts[risk] = risk_counts.get(risk, 0) + 1
        total_endpoints += len(item.get("endpoints", []))

    lines.append("**时间**: {}".format(report.get("analysis_time", "?")))
    lines.append("")
    lines.append("**变更文件**: {} 个".format(total_files))
    lines.append("")
    lines.append("**受影响 Facade**: {} 个，涉及 {} 个接口".format(len(interfaces), total_endpoints))
    lines.append("")

    indirect = report.get("indirect_affected", [])
    if indirect:
        lines.append("**间接影响（低风险）**: {} 个 Facade 引用变更类但未直接调用变更方法，已降级，详见报告".format(len(indirect)))
        lines.append("")

    risk_parts = []
    if risk_counts["high"] > 0:
        risk_parts.append("高 {}".format(risk_counts["high"]))
    if risk_counts["medium"] > 0:
        risk_parts.append("中 {}".format(risk_counts["medium"]))
    if risk_counts["low"] > 0:
        risk_parts.append("低 {}".format(risk_counts["low"]))
    if risk_counts["manual"] > 0:
        risk_parts.append("需评估 {}".format(risk_counts["manual"]))
    if risk_parts:
        lines.append("**风险分布**: {}".format(" / ".join(risk_parts)))
        lines.append("")

    if interfaces:
        facade_names = [item.get("facade", "?") for item in interfaces]
        lines.append("**涉及模块**: {}".format("、".join(facade_names)))
        lines.append("")

    # 报告下载链接
    if report_url:
        lines.append("[>>> 下载详细报告（构建物）]({})".format(report_url))
    else:
        lines.append("> 详细变更见下方消息")

    return "\n".join(lines)


