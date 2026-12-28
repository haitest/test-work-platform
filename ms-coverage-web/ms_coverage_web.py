"""
MS 场景用例覆盖分析 - 本地 Web 工具

功能：提供本地 Web 页面，上传流水线产出的 impact-report.json，
     一键执行 MeterSphere 覆盖分析，生成带覆盖率的完整报告。

使用：
    python ms_coverage_web.py [--port 9527]

依赖：
    pip install cryptography
"""

import json
import os
import re
import sys
import threading
import traceback
from datetime import datetime
from html import escape as html_escape
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    from http.server import ThreadingHTTPServer
except ImportError:
    ThreadingHTTPServer = None

# 确保当前目录在 sys.path 中
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from metersphere.client import MeterSphereClient, MeterSphereAuthError
from metersphere.coverage import analyze_coverage
from metersphere.executor import (
    run_batch_execution,
    generate_execution_md,
    collect_executable_scenarios,
    fetch_env_options,
)
from notify.report_generator import generate_md_report
from priceconfig import aggregator as priceconfig_aggregator

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

# 接口速查台工作目录（parse.py / build.py 所在），用于 /lookup 页面与一键刷新
LOOKUP_WORKBENCH_DIR = os.path.join(os.path.dirname(BASE_DIR), "api-workbench")

# 字符串工具箱：主源在 qa_tools/sql-formatter/index.html，
# 同目录 toolbox.html 为部署副本（源缺失时兜底）
TOOLBOX_SOURCE = os.path.join(os.path.dirname(BASE_DIR), "sql-formatter", "index.html")
TOOLBOX_COPY = os.path.join(BASE_DIR, "toolbox.html")

# 时间戳查询工具（独立页面）
TIMESTAMP_FILE = os.path.join(BASE_DIR, "timestamp.html")

# 加解密工具：复用 encryptionplatform 的 Java 端侧加解密（EncryptionUtil）
# 编译产物 + lib/* 依赖（bcprov / hutool / fastjson2）通过 java -cp 调用 CliMain
CRYPTO_BASE = r"D:\encryptionplatform"
CRYPTO_CLASSES = os.path.join(CRYPTO_BASE, "target", "classes")
CRYPTO_LIB = os.path.join(CRYPTO_BASE, "lib")
CRYPTO_CP = CRYPTO_CLASSES + os.pathsep + os.path.join(CRYPTO_LIB, "*")
CRYPTO_ENDPOINTS = ("miniapp", "workflow", "backstage", "enterprise", "app", "dh5", "uh5", "openapi")

DEFAULT_CONFIG = {
    "baseUrl": "http://metersphere.test.uupt.com:8081",
    "projectId": "170dcb2c-26f5-4973-966c-bcf073775e6f",
    "accessKey": "",
    "secretKey": "",
    "resourcePoolId": "",
}


def load_config():
    """加载配置文件"""
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def save_config(config):
    """保存配置到文件"""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def validate_report(report):
    """校验上传内容是否为合格的代码探查分析结果，返回错误信息或 None"""
    if not isinstance(report, dict):
        return "请上传正确的代码探查分析结果（内容不是有效的 JSON 对象）"
    if not isinstance(report.get("affected_interfaces"), list):
        return "请上传正确的代码探查分析结果（缺少 affected_interfaces 字段）"
    return None


# ============================================================
# 手动地址 / Swagger 入口：解析与合成 report
# ============================================================

SWAGGER_METHODS = ("get", "post", "put", "delete", "patch")
MAX_MANUAL_ENDPOINTS = 500
MAX_SWAGGER_ENDPOINTS = 1000


def parse_endpoint_text(text):
    """
    分词手动输入的接口地址：按逗号/中文逗号/分号/换行拆分，
    去空白、去重（按小写归一化去重），返回 [{"method": "", "path": ...}]。
    """
    items = []
    seen = set()
    for raw in re.split(r"[,，;；\n\r]+", text or ""):
        p = raw.strip()
        if not p:
            continue
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append({"method": "", "path": p})
    return items


def parse_swagger_text(text):
    """
    解析 Swagger 2.0 / OpenAPI 3.x JSON，提取 method+path 接口列表。
    basePath 会拼接到每条 path 前；解析失败抛 ValueError。
    """
    try:
        doc = json.loads(text)
    except Exception:
        raise ValueError("文件不是有效的 JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
        raise ValueError("不是有效的 Swagger 文档（缺少 paths 对象）")

    base = (doc.get("basePath") or "").strip("/")
    items = []
    seen = set()
    for path, ops in doc["paths"].items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(ops, dict):
            continue
        full = "/" + base + path if base else path
        for m in SWAGGER_METHODS:
            if m in ops:
                key = (m, full.lower())
                if key not in seen:
                    seen.add(key)
                    items.append({"method": m.upper(), "path": full})
    if not items:
        raise ValueError("Swagger 解析结果为空（paths 下没有 get/post/put/delete/patch 接口）")
    return items


def build_endpoints_report(items, source, title=""):
    """
    将接口列表转换为覆盖分析管线可消费的 report 结构（path_mode 标记走路径导向匹配）。
    facade 列展示 HTTP method（手动地址无 method 时为 ANY）。
    """
    interfaces = []
    for it in items:
        method = (it.get("method") or "").upper()
        interfaces.append({
            "facade": method or "ANY",
            "method": method,
            "api_path": it["path"],
            "endpoints": [it["path"]],
            "path_mode": True,
        })
    return {
        "source": source,
        "title": title,
        "affected_interfaces": interfaces,
    }


def _start_analysis_task(report, config):
    """占用唯一分析任务槽并启动后台线程；返回错误信息或 None。"""
    with TASK_LOCK:
        if TASK_STATE["status"] == "running":
            return "已有分析任务正在执行，请稍候"
        TASK_STATE.update({
            "status": "running",
            "progress": 0,
            "message": "准备中...",
            "report": None,
            "error": None,
        })
    print("\n[分析] 开始执行 MS 覆盖分析（来源: {}）...".format(report.get("source", "impact")))
    threading.Thread(target=_run_task, args=(report, config), daemon=True).start()
    return None


# ============================================================
# 后台分析任务状态
# ============================================================

TASK_STATE = {
    "status": "idle",   # idle / running / done / error
    "progress": 0,
    "message": "",
    "report": None,
    "error": None,
}
TASK_LOCK = threading.Lock()


def _task_progress_cb(percent, message):
    """进度回调：由 analyze_coverage 在后台线程中调用"""
    TASK_STATE["progress"] = int(percent)
    TASK_STATE["message"] = message


def _run_task(report, config):
    """后台线程：执行 MS 覆盖分析并更新任务状态"""
    try:
        analyze_coverage(report, {"meterSphere": config}, progress_cb=_task_progress_cb)
        coverage = report.get("coverage") or {}
        if not coverage.get("enabled", False):
            TASK_STATE.update({
                "status": "error",
                "progress": 0,
                "message": "",
                "error": coverage.get("note") or "覆盖分析未执行",
            })
            return
        TASK_STATE.update({
            "status": "done",
            "progress": 100,
            "message": "分析完成",
            "report": report,
        })
        print("[分析] 完成。覆盖率 {}".format(coverage.get("coverage_rate", "-")))
    except Exception as e:
        traceback.print_exc()
        TASK_STATE.update({
            "status": "error",
            "message": "",
            "error": "分析异常: {}".format(e),
        })


# ============================================================
# 批量执行任务状态（与覆盖分析任务相互独立）
# ============================================================

EXEC_STATE = {
    "status": "idle",   # idle / running / done / error
    "progress": 0,
    "message": "",
    "execution": None,
    "error": None,
}
EXEC_LOCK = threading.Lock()


def _exec_progress_cb(percent, message):
    """进度回调：由 run_batch_execution 在后台线程中调用"""
    EXEC_STATE["progress"] = int(percent)
    EXEC_STATE["message"] = message


def _run_exec_task(report, config, env_map=None, env_map_names=None):
    """后台线程：执行 MS 场景批量执行并更新任务状态"""
    try:
        execution = run_batch_execution(
            report, {"meterSphere": config}, progress_cb=_exec_progress_cb,
            env_map=env_map, env_map_names=env_map_names)
        if not execution.get("enabled", False):
            EXEC_STATE.update({
                "status": "error",
                "progress": 0,
                "message": "",
                "error": execution.get("note") or "批量执行未执行",
            })
            return
        EXEC_STATE.update({
            "status": "done",
            "progress": 100,
            "message": "批量执行完成",
            "execution": execution,
        })
        print("[批量执行] 完成。成功率 {}".format(execution.get("success_rate", "-")))
    except Exception as e:
        traceback.print_exc()
        EXEC_STATE.update({
            "status": "error",
            "message": "",
            "error": "批量执行异常: {}".format(e),
        })


# ============================================================
# HTML 页面
# ============================================================

HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>自动化测试工作台</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f0f2f5; color: #333; min-height: 100vh; }
.container { max-width: 1200px; width: 100%; padding: 0; }
h1 { font-size: 22px; font-weight: 600; margin-bottom: 8px; color: #1a1a1a; }
.subtitle { color: #666; font-size: 14px; margin-bottom: 24px; }
.card { background: #fff; border-radius: 8px; padding: 20px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
.card-title { font-size: 15px; font-weight: 600; margin-bottom: 12px; color: #1a1a1a; }
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px; }
.form-group { display: flex; flex-direction: column; }
.form-group.full { grid-column: 1 / -1; }
label { font-size: 13px; color: #555; margin-bottom: 4px; }
input[type="text"], input[type="password"] {
    padding: 8px 12px; border: 1px solid #d9d9d9; border-radius: 6px;
    font-size: 14px; transition: border-color 0.2s;
}
input:focus { outline: none; border-color: #4096ff; box-shadow: 0 0 0 2px rgba(64,150,255,0.1); }
.btn { display: inline-flex; align-items: center; gap: 6px; padding: 8px 20px; border: none; border-radius: 6px; font-size: 14px; cursor: pointer; transition: all 0.2s; }
.btn-primary { background: #4096ff; color: #fff; }
.btn-primary:hover { background: #1677ff; }
.btn-primary:disabled { background: #d9d9d9; cursor: not-allowed; }
.btn-secondary { background: #f5f5f5; color: #333; border: 1px solid #d9d9d9; }
.btn-secondary:hover { background: #e8e8e8; }
.btn-success { background: #52c41a; color: #fff; }
.btn-success:hover { background: #389e0d; }
.upload-area {
    border: 2px dashed #d9d9d9; border-radius: 8px; padding: 32px;
    text-align: center; cursor: pointer; transition: all 0.2s;
}
.upload-area:hover, .upload-area.dragover { border-color: #4096ff; background: #f0f7ff; }
.upload-area.has-file { border-color: #52c41a; background: #f6ffed; }
.upload-icon { font-size: 32px; margin-bottom: 8px; }
.upload-text { color: #666; font-size: 14px; }
.file-name { color: #52c41a; font-weight: 500; margin-top: 8px; }
.result-section { display: none; }
.result-section.visible { display: block; }
.stats { display: grid; grid-template-columns: repeat(6, 1fr); gap: 12px; margin-bottom: 16px; }
.stat-item { background: #fafafa; border-radius: 8px; padding: 16px 14px; text-align: center; border-left: 4px solid #e8e8e8; transition: all 0.15s; }
.stat-item:hover { box-shadow: 0 2px 8px rgba(0,0,0,0.06); }
.stat-value { font-size: 28px; font-weight: 700; color: #1a1a1a; line-height: 1.2; }
.stat-label { font-size: 12px; color: #888; margin-top: 6px; }
.stat-value.covered { color: #52c41a; }
.stat-value.uncovered { color: #ff4d4f; }
.stat-value.external { color: #fa8c16; }
.stat-value.trash { color: #8c8c8c; }
.stat-item.covered { border-left-color: #52c41a; }
.stat-item.uncovered { border-left-color: #ff4d4f; }
.stat-item.external { border-left-color: #fa8c16; }
.stat-item.trash { border-left-color: #8c8c8c; }
.stats .stat-item:nth-child(1) { border-left-color: #d9d9d9; }
.stats .stat-item:nth-child(2) { border-left-color: #52c41a; }
.stats .stat-item:nth-child(3) { border-left-color: #fa8c16; }
.stats .stat-item:nth-child(4) { border-left-color: #ff4d4f; }
.stats .stat-item:nth-child(5) { border-left-color: #8c8c8c; }
.stats .stat-item:nth-child(6) { border-left-color: #4096ff; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 8px 12px; text-align: left; border-bottom: 1px solid #f0f0f0; }
th { background: #fafafa; font-weight: 500; color: #555; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 12px; }
.badge-covered { background: #f6ffed; color: #52c41a; border: 1px solid #b7eb8f; }
.badge-uncovered { background: #fff2f0; color: #ff4d4f; border: 1px solid #ffccc7; }
.badge-nomatch { background: #fffbe6; color: #faad14; border: 1px solid #ffe58f; }
.badge-external { background: #fff7e6; color: #fa8c16; border: 1px solid #ffd591; }
.badge-trash { background: #f5f5f5; color: #8c8c8c; border: 1px solid #d9d9d9; }
.dup-tag { display: inline-block; margin-left: 6px; padding: 0 6px; font-size: 11px; color: #722ed1; background: #f9f0ff; border: 1px solid #d3adf7; border-radius: 3px; cursor: help; vertical-align: middle; }
.lookup-link { color: #1677ff; text-decoration: none; font-size: 12px; white-space: nowrap; }
.lookup-link:hover { text-decoration: underline; }
.scenario-list { font-size: 12px; color: #666; max-height: 60px; overflow-y: auto; }
.scenario-list .ext-proj { color: #fa8c16; }
.progress-section { display: none; margin-bottom: 16px; }
.progress-section.visible { display: block; }
.progress-bar { height: 10px; background: #f0f0f0; border-radius: 5px; overflow: hidden; }
.progress-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #4096ff, #1677ff); border-radius: 5px; transition: width 0.3s ease; }
.progress-text { text-align: center; color: #666; font-size: 13px; margin-top: 8px; }
.error-msg { background: #fff2f0; border: 1px solid #ffccc7; border-radius: 6px; padding: 12px; color: #ff4d4f; font-size: 14px; margin-top: 12px; display: none; }
.error-msg.visible { display: block; }
.download-btns { display: flex; gap: 12px; margin-top: 16px; }
.toggle-btn { font-size: 13px; color: #4096ff; cursor: pointer; margin-bottom: 12px; display: inline-block; }
.config-panel { display: none; }
.config-panel.visible { display: block; }
.tabs { display: flex; gap: 4px; border-bottom: 1px solid #e8e8e8; margin-bottom: 16px; }
.tab { padding: 8px 18px; border: none; background: none; font-size: 14px; color: #666; cursor: pointer; border-bottom: 2px solid transparent; transition: all 0.2s; }
.tab:hover { color: #4096ff; }
.tab.active { color: #4096ff; font-weight: 600; border-bottom-color: #4096ff; }
.tab-panel { display: none; }
.tab-panel.active { display: block; }
textarea {
    width: 100%; padding: 10px 12px; border: 1px solid #d9d9d9; border-radius: 6px;
    font-size: 13px; font-family: monospace; resize: vertical; min-height: 90px;
}
textarea:focus { outline: none; border-color: #4096ff; box-shadow: 0 0 0 2px rgba(64,150,255,0.1); }
.input-hint { color: #999; font-size: 12px; margin-top: 6px; }
.filter-bar { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
.filter-btn { padding: 4px 14px; border: 1px solid #d9d9d9; background: #fafafa; border-radius: 14px; font-size: 12px; color: #555; cursor: pointer; transition: all 0.2s; }
.filter-btn:hover { border-color: #4096ff; color: #4096ff; }
.filter-btn.active { background: #4096ff; border-color: #4096ff; color: #fff; }

/* ===== 加解密工具 ===== */
.crypto-input, .crypto-select { width: 100%; box-sizing: border-box; }
.crypto-select { padding: 8px 12px; border: 1px solid #d9d9d9; border-radius: 6px; font-size: 14px; background: #fff; }
.crypto-select:focus { outline: none; border-color: #4096ff; box-shadow: 0 0 0 2px rgba(64,150,255,0.1); }
.crypto-seg { display: inline-flex; border: 1px solid #d9d9d9; border-radius: 6px; overflow: hidden; }
.crypto-seg-btn { padding: 9px 22px; border: none; background: #fff; font-size: 14px; cursor: pointer; transition: all 0.15s; color: #333; }
.crypto-seg-btn + .crypto-seg-btn { border-left: 1px solid #d9d9d9; }
.crypto-seg-btn.active { background: #4096ff; color: #fff; }
.crypto-bar { display: flex; gap: 12px; align-items: center; }
.crypto-result-card { margin-top: 0; }
.crypto-result-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.crypto-result-title { font-size: 15px; font-weight: 600; color: #1a1a1a; }
.crypto-badge { font-size: 12px; padding: 2px 10px; border-radius: 999px; background: #f0f7ff; color: #1677ff; }
.crypto-badge.json { background: #f0f7ff; color: #1677ff; }
.crypto-badge.url { background: #fff7e6; color: #fa8c16; }
.crypto-badge.plain { background: #f5f5f5; color: #888; }
.crypto-badge.error { background: #fff1f0; color: #ff4d4f; }
.crypto-badge.query { background: #f6ffed; color: #52c41a; }
.crypto-result-actions { margin-left: auto; display: flex; gap: 8px; }
.btn-sm { padding: 5px 14px; font-size: 13px; }
.crypto-result-body {
  background: #f7f8fa; border: 1px solid #e8e8e8; border-radius: 6px; padding: 14px;
  font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
  font-size: 13px; line-height: 1.6; margin: 0; white-space: pre-wrap; word-break: break-all; max-height: 520px; overflow: auto;
}

/* ===== 页面头部条 ===== */
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 4px 4px 18px; margin-bottom: 20px; border-bottom: 1px solid #f0f0f0; }
.page-head .head-left { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.page-head h1 { font-size: 20px; font-weight: 600; color: #1a1a1a; margin: 0; }
.page-head .subtitle { color: #888; font-size: 13px; margin: 0; }
.page-head .actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; padding-top: 2px; }

/* ===== 工作台布局 ===== */
.layout { display: flex; min-height: 100vh; }
.sidebar { width: 202px; background: #fff; border-right: 1px solid #e8e8e8; padding: 18px 12px; flex-shrink: 0; position: sticky; top: 0; height: 100vh; box-sizing: border-box; display: flex; flex-direction: column; }
.sidebar-foot { padding: 12px 14px; border-top: 1px solid #f0f0f0; margin-top: auto; font-size: 12px; color: #999; }
.sidebar-foot .foot-ver { margin-bottom: 8px; }
.sidebar-foot .foot-link { color: #4096ff; text-decoration: none; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
.sidebar-foot .foot-link:hover { text-decoration: underline; }
.brand { display: flex; align-items: center; gap: 7px; font-size: 14.5px; font-weight: 700; color: #1a1a1a; padding: 4px 8px 18px; white-space: nowrap; }
.brand-ico { color: #4096ff; flex-shrink: 0; }
.nav-item { display: flex; align-items: center; gap: 8px; padding: 10px 12px; border-radius: 8px; font-size: 13.5px; color: #555; cursor: pointer; margin-bottom: 4px; transition: all 0.15s; white-space: nowrap; }
.nav-item:hover { background: #f5f7fa; color: #333; }
.nav-item.active { background: #eaf3ff; color: #1677ff; font-weight: 600; }
.nav-ico { flex-shrink: 0; }
.main { flex: 1; min-width: 0; padding: 24px 28px; }
.view { display: none; }
.view.active { display: block; }
.lookup-frame { width: 100%; height: calc(100vh - 48px); border: none; border-radius: 8px; background: #fff; }

/* ===== 接口详情抽屉 ===== */
.drawer-overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.35); z-index: 900; opacity: 0; visibility: hidden; transition: opacity 0.25s; }
.drawer-overlay.visible { opacity: 1; visibility: visible; }
.drawer { position: fixed; top: 0; right: 0; width: 720px; max-width: 92vw; height: 100vh; background: #fff; z-index: 901; box-shadow: -4px 0 20px rgba(0,0,0,0.12); transform: translateX(100%); transition: transform 0.28s ease; display: flex; flex-direction: column; }
.drawer.visible { transform: translateX(0); }
.drawer-head { display: flex; align-items: center; justify-content: space-between; padding: 16px 20px; border-bottom: 1px solid #f0f0f0; flex-shrink: 0; }
.drawer-title { font-size: 16px; font-weight: 600; color: #1a1a1a; }
.drawer-close { border: none; background: none; font-size: 26px; line-height: 1; color: #999; cursor: pointer; padding: 4px 10px; border-radius: 6px; }
.drawer-close:hover { background: #f5f5f5; color: #333; }
.drawer-body { flex: 1; overflow-y: auto; padding: 20px; }

/* ===== 接口详情内容 ===== */
.lookup-btn { border: none; background: none; color: #1677ff; font-size: 12px; cursor: pointer; padding: 0; }
.lookup-btn:hover { text-decoration: underline; }
.lookup-btn.collapse { color: #ff4d4f; }
.detail-loading { color: #999; text-align: center; padding: 40px 0; font-size: 14px; }
.detail-empty { color: #999; text-align: center; padding: 40px 0; }
.detail-head-cn { font-size: 20px; font-weight: 700; color: #1a1a1a; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }
.detail-head-en { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; color: #4096ff; margin-bottom: 10px; word-break: break-all; }
.detail-path { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: #555; background: #f6f8fa; padding: 6px 10px; border-radius: 6px; margin-bottom: 10px; word-break: break-all; }
.detail-meta { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; font-size: 12px; color: #888; }
.detail-meta .tag { background: #f0f2f5; padding: 2px 10px; border-radius: 999px; }
.detail-meta .tag b { color: #444; font-weight: 600; }
.m-badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600; color: #fff; }
.m-POST { background: #1677ff; }
.m-GET { background: #52c41a; }
.m-PUT { background: #fa8c16; }
.m-DELETE { background: #ff4d4f; }
.m-OTHER { background: #8c8c8c; }
.detail-sec { border: 1px solid #f0f0f0; border-radius: 8px; margin-bottom: 12px; overflow: hidden; }
.detail-sec > summary { list-style: none; cursor: pointer; padding: 10px 14px; font-size: 14px; font-weight: 600; color: #333; background: #fafafa; display: flex; align-items: center; gap: 8px; }
.detail-sec > summary::-webkit-details-marker { display: none; }
.detail-sec > summary::after { content: '▾'; margin-left: auto; color: #bbb; transition: transform 0.2s; }
.detail-sec:not([open]) > summary::after { transform: rotate(-90deg); }
.detail-sec-body { padding: 12px 14px; }
.detail-sec pre { background: #f6f8fa; padding: 12px; border-radius: 6px; font-size: 12px; line-height: 1.6; overflow-x: auto; white-space: pre-wrap; word-break: break-all; margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.detail-sec table { width: 100%; border-collapse: collapse; font-size: 12px; }
.detail-sec th, .detail-sec td { padding: 6px 8px; border: 1px solid #f0f0f0; text-align: left; vertical-align: top; word-break: break-all; }
.detail-sec th { background: #fafafa; font-weight: 600; color: #555; }
.detail-sec td.err-code { color: #ff4d4f; font-family: monospace; white-space: nowrap; }
.detail-sec ul.logic-list { margin: 0; padding-left: 18px; }
.detail-sec ul.logic-list li { margin-bottom: 6px; line-height: 1.6; }
.detail-sec .logic-text { line-height: 1.7; color: #444; }
.detail-sec .sql-case { display: inline-block; margin: 8px 0 6px; padding: 2px 10px; border-radius: 5px; background: #eef4fb; border: 1px solid #dbe7f5; color: #4096ff; font-size: 12px; font-weight: 700; }

@media (max-width: 768px) {
    .sidebar { width: 160px; padding: 12px 8px; }
    .main { padding: 12px; }
    .brand { font-size: 14px; }
    .drawer { width: 100vw; max-width: 100vw; }
}
</style>
</head>
<body>
<div class="layout">
<aside class="sidebar">
    <div class="brand"><svg class="brand-ico" viewBox="0 0 24 24" width="20" height="20"><path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" fill="currentColor"/></svg>自动化测试工作台</div>
    <div class="nav-item active" id="nav-coverage" onclick="switchNav('coverage')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><path d="M4 6h16M4 12h16M4 18h10" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>场景用例覆盖分析</div>
    <div class="nav-item" id="nav-lookup" onclick="switchNav('lookup')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><circle cx="11" cy="11" r="7" stroke="currentColor" stroke-width="2" fill="none"/><path d="m21 21-4.3-4.3" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>接口速查</div>
    <div class="nav-item" id="nav-toolbox" onclick="switchNav('toolbox')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><path d="M9 4H6a2 2 0 0 0-2 2v3M15 4h3a2 2 0 0 1 2 2v3M9 20H6a2 2 0 0 1-2-2v-3M15 20h3a2 2 0 0 0 2-2v-3" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/><path d="m13.5 8.5-3 7M9 8.5h.01M15 15.5h.01" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>字符串工具箱</div>
    <div class="nav-item" id="nav-timestamp" onclick="switchNav('timestamp')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" fill="none"/><path d="M12 7v5l3 3" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/></svg>时间戳查询</div>
    <div class="nav-item" id="nav-field" onclick="switchNav('field')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><path d="M3 5h18l-7 8v5l-4 2v-7L3 5z" stroke="currentColor" stroke-width="2" fill="none" stroke-linejoin="round"/></svg>字段提取工具</div>
    <div class="nav-item" id="nav-crypto" onclick="switchNav('crypto')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><rect x="4" y="11" width="16" height="9" rx="2" stroke="currentColor" stroke-width="2" fill="none"/><path d="M8 11V7a4 4 0 0 1 8 0v4" stroke="currentColor" stroke-width="2" fill="none"/></svg>加解密工具</div>
    <div class="nav-item" id="nav-priceconfig" onclick="switchNav('priceconfig')"><svg class="nav-ico" viewBox="0 0 24 24" width="18" height="18"><path d="M3 3v18h18" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round"/><path d="M7 14l3-3 3 3 5-6" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>计价配置查询</div>
<div class="sidebar-foot">
    <div class="foot-ver">v1.0</div>
    <a class="foot-link" href="https://www.workbuddy.cn/docs/workbuddy/Overview" target="_blank" rel="noopener">📘 使用文档</a>
</div>
</aside>
<main class="main">
<div class="view active" id="view-coverage">
<div class="container">
    <div class="page-head">
        <div class="head-left">
            <h1>场景用例覆盖分析</h1>
            <p class="subtitle">上传影响分析报告、输入接口地址或上传 Swagger 文档，自动匹配 MeterSphere 场景用例覆盖情况</p>
        </div>
        <div class="actions">
            <button class="btn btn-secondary" onclick="toggleConfig()">⚙️ 配置</button>
            <button class="btn btn-secondary" onclick="switchNav('lookup')">🔍 接口速查</button>
            <button class="btn btn-secondary" onclick="switchNav('toolbox')">🔧 字符串工具箱</button>
        </div>
    </div>

    <!-- 配置区 -->
    <div class="card">
        <span class="toggle-btn" onclick="toggleConfig()">⚙️ MeterSphere 配置</span>
        <div id="configPanel" class="config-panel">
            <div class="form-row">
                <div class="form-group">
                    <label>MS 访问地址</label>
                    <input type="text" id="baseUrl" placeholder="http://metersphere.test.uupt.com:8081">
                </div>
                <div class="form-group">
                    <label>项目 ID</label>
                    <input type="text" id="projectId" placeholder="projectId">
                </div>
            </div>
            <div class="form-row">
                <div class="form-group">
                    <label>Access Key</label>
                    <input type="text" id="accessKey" placeholder="accessKey">
                </div>
                <div class="form-group">
                    <label>Secret Key</label>
                    <input type="password" id="secretKey" placeholder="secretKey">
                </div>
            </div>
            <div class="form-row">
                <div class="form-group">
                    <label>资源池 ID（可选，集合报告执行用）</label>
                    <input type="text" id="resourcePoolId" placeholder="resourcePoolId，留空使用默认">
                </div>
            </div>
            <button class="btn btn-secondary" onclick="saveConfig()">保存配置</button>
        </div>
    </div>

    <!-- 输入区（三标签） -->
    <div class="card">
        <div class="tabs">
            <button class="tab active" id="tab-impact" onclick="switchTab('impact')">影响分析报告</button>
            <button class="tab" id="tab-manual" onclick="switchTab('manual')">接口地址</button>
            <button class="tab" id="tab-swagger" onclick="switchTab('swagger')">Swagger 文档</button>
        </div>

        <div class="tab-panel active" id="panel-impact">
            <div class="upload-area" id="uploadArea" onclick="document.getElementById('fileInput').click()">
                <div class="upload-icon">📄</div>
                <div class="upload-text">点击或拖拽上传 impact-report.json</div>
                <div class="file-name" id="fileName"></div>
            </div>
            <input type="file" id="fileInput" accept=".json" style="display:none" onchange="handleFile(this.files[0])">
        </div>

        <div class="tab-panel" id="panel-manual">
            <textarea id="manualInput" placeholder="输入接口地址，多个用逗号分隔，例如：&#10;/api/v1/baseDriver/verifyLoginPassword, /api/v1/driver/detail/get, http://host/api/v1/order/list"></textarea>
            <div class="input-hint">支持完整 URL 或纯路径；自动去协议/域名/查询串；逗号、中文逗号、分号、换行均可分隔，自动去重。</div>
        </div>

        <div class="tab-panel" id="panel-swagger">
            <div class="upload-area" id="swaggerUploadArea" onclick="document.getElementById('swaggerFileInput').click()">
                <div class="upload-icon">🧾</div>
                <div class="upload-text">点击或拖拽上传 Swagger 2.0 / OpenAPI 3.x JSON 文档</div>
                <div class="file-name" id="swaggerFileName"></div>
            </div>
            <input type="file" id="swaggerFileInput" accept=".json" style="display:none" onchange="handleSwaggerFile(this.files[0])">
            <div class="input-hint">自动解析 paths × methods（get/post/put/delete/patch），按 method+path 统计覆盖。</div>
        </div>

        <div style="text-align:center; margin-top:16px;">
            <button class="btn btn-primary" id="analyzeBtn" onclick="startAnalysis()" disabled>开始分析</button>
        </div>
    </div>

    <!-- 分析进度 -->
    <div class="card progress-section" id="progressSection">
        <div class="card-title">分析进度</div>
        <div class="progress-bar"><div class="progress-fill" id="progressFill"></div></div>
        <div class="progress-text" id="progressText">准备中...</div>
    </div>

    <!-- 错误提示 -->
    <div class="error-msg" id="errorMsg"></div>

    <!-- 结果区 -->
    <div class="result-section" id="resultSection">
        <div class="card">
            <div class="card-title">覆盖分析结果</div>
            <div class="stats">
                <div class="stat-item"><div class="stat-value" id="statTotal">0</div><div class="stat-label">总端点</div></div>
                <div class="stat-item"><div class="stat-value covered" id="statCovered">0</div><div class="stat-label">已覆盖</div></div>
                <div class="stat-item"><div class="stat-value external" id="statExternal">0</div><div class="stat-label">外部覆盖</div></div>
                <div class="stat-item"><div class="stat-value uncovered" id="statUncovered">0</div><div class="stat-label">未覆盖</div></div>
                <div class="stat-item"><div class="stat-value trash" id="statTrash">0</div><div class="stat-label">已废弃</div></div>
                <div class="stat-item"><div class="stat-value" id="statRate">0%</div><div class="stat-label">覆盖率（不含已废弃）</div></div>
            </div>
            <div class="filter-bar" id="filterBar">
                <button class="filter-btn active" onclick="applyFilter('all')">全部 <span id="fCountAll">0</span></button>
                <button class="filter-btn" onclick="applyFilter('covered')">有场景用例 <span id="fCountCovered">0</span></button>
                <button class="filter-btn" onclick="applyFilter('nocase')">有定义无用例 <span id="fCountNocase">0</span></button>
                <button class="filter-btn" onclick="applyFilter('trash')">已废弃 <span id="fCountTrash">0</span></button>
                <button class="filter-btn" onclick="applyFilter('nomatch')">MS 无接口定义 <span id="fCountNomatch">0</span></button>
            </div>
            <table>
                <thead><tr><th>Facade/方法</th><th>接口路径</th><th>状态</th><th>关联场景用例编号</th><th>分析</th></tr></thead>
                <tbody id="resultTable"></tbody>
            </table>
            <div class="download-btns">
                <button class="btn btn-success" onclick="downloadJSON()">下载 JSON 报告</button>
                <button class="btn btn-success" onclick="downloadMD()">下载 MD 报告</button>
            </div>
        </div>

        <!-- 批量执行卡片 -->
        <div class="card" id="execCard">
            <div class="card-title">批量执行已覆盖场景用例</div>
            <p style="color:#666;font-size:13px;margin-bottom:12px;">
                覆盖分析发现 <b id="execScenarioCount" style="color:#1677ff;">0</b> 个当前项目场景用例可批量执行
                （默认使用场景自身配置的环境，可在下方手动选择，失败不重试）
            </p>
            <div id="envSelectSection" style="display:none;margin-bottom:14px;">
                <div style="font-size:13px;color:#333;font-weight:600;margin-bottom:6px;">
                    运行环境选择
                    <button class="btn btn-secondary" style="margin-left:10px;padding:3px 10px;font-size:12px;" onclick="loadEnvOptions()">刷新环境列表</button>
                </div>
                <div id="envSelectList"></div>
            </div>
            <button class="btn btn-primary" id="execBtn" onclick="startExecution()" disabled>开始批量执行</button>
            <div class="progress-section" id="execProgressSection" style="margin-top:16px;">
                <div class="progress-bar"><div class="progress-fill" id="execProgressFill"></div></div>
                <div class="progress-text" id="execProgressText">准备中...</div>
            </div>
            <div class="error-msg" id="execErrorMsg"></div>
            <div class="result-section" id="execResultSection" style="margin-top:16px;">
                <div class="stats" style="grid-template-columns:repeat(6,1fr);">
                    <div class="stat-item"><div class="stat-value" id="execStatTotal">0</div><div class="stat-label">执行场景</div></div>
                    <div class="stat-item"><div class="stat-value covered" id="execStatSuccess">0</div><div class="stat-label">成功</div></div>
                    <div class="stat-item"><div class="stat-value uncovered" id="execStatError">0</div><div class="stat-label">失败</div></div>
                    <div class="stat-item"><div class="stat-value" id="execStatTimeout">0</div><div class="stat-label">超时</div></div>
                    <div class="stat-item"><div class="stat-value" id="execStatSubmitFailed">0</div><div class="stat-label">提交失败</div></div>
                    <div class="stat-item"><div class="stat-value" id="execStatRate">0%</div><div class="stat-label">成功率</div></div>
                </div>
                <div id="execSetReports" style="display:none;color:#444;font-size:13px;margin:12px 0;line-height:1.8;"></div>
                <table>
                    <thead><tr><th>编号</th><th>场景名称</th><th>状态</th><th>关联变更端点</th><th>失败原因</th></tr></thead>
                    <tbody id="execResultTable"></tbody>
                </table>
                <div class="download-btns">
                    <button class="btn btn-success" onclick="downloadExecMD()">下载集合报告(MD)</button>
                </div>
            </div>
        </div>
    </div>
</div>
</div><!-- /view-coverage -->

<div class="view" id="view-lookup">
    <iframe class="lookup-frame" src="/lookup" title="接口速查"></iframe>
</div>

<div class="view" id="view-toolbox">
    <iframe class="lookup-frame" id="toolboxFrame" data-src="/toolbox" title="字符串工具箱"></iframe>
</div>

<div class="view" id="view-timestamp">
    <iframe class="lookup-frame" id="timestampFrame" data-src="/timestamp" title="时间戳查询"></iframe>
</div>

<div class="view" id="view-field">
    <iframe class="lookup-frame" id="fieldFrame" data-src="/field-extractor" title="字段提取工具"></iframe>
</div>

<div class="view" id="view-crypto">
<div class="container">
    <div class="page-head">
        <div class="head-left">
            <h1>加解密工具</h1>
            <p class="subtitle">复用 EncryptionUtil 端侧加解密，输入参数自动输出加密/解密结果，解密结果自动格式化</p>
        </div>
    </div>

    <div class="card">
        <div class="form-row">
            <div class="form-group">
                <label>端类型</label>
                <select id="cryptoEndpoint" class="crypto-select">
                    <option value="miniapp">小程序端</option>
                    <option value="workflow">ATS 工作流</option>
                    <option value="backstage">后台管理</option>
                    <option value="enterprise">企业 PC 端</option>
                    <option value="app">APP 端</option>
                    <option value="dh5">跑男 H5</option>
                    <option value="uh5">用户 H5</option>
                    <option value="openapi">开放平台</option>
                </select>
            </div>
            <div class="form-group">
                <label>操作</label>
                <div class="crypto-seg">
                    <button type="button" class="crypto-seg-btn active" id="cryptoModeEnc">加密</button>
                    <button type="button" class="crypto-seg-btn" id="cryptoModeDec">解密</button>
                </div>
            </div>
            <div class="form-group">
                <label id="cryptoKeyLabel">密钥（token）</label>
                <input type="text" id="cryptoKey" class="crypto-input" placeholder="请输入密钥 / token">
            </div>
        </div>
        <div class="form-row">
            <div class="form-group full">
                <label id="cryptoContentLabel">待加密内容</label>
                <textarea id="cryptoContent" rows="7" placeholder="请输入待加密的内容"></textarea>
            </div>
        </div>
        <div class="crypto-bar">
            <button class="btn btn-primary" id="cryptoRun">执行</button>
            <button class="btn btn-secondary" id="cryptoClear">清空</button>
        </div>
    </div>

    <div class="card crypto-result-card" id="cryptoResultCard" style="display:none;">
        <div class="crypto-result-head">
            <span class="crypto-result-title">结果</span>
            <span class="crypto-badge" id="cryptoBadge"></span>
            <span class="crypto-result-actions">
                <button class="btn btn-secondary btn-sm" id="cryptoToggle">查看原样</button>
                <button class="btn btn-secondary btn-sm" id="cryptoCopy">复制</button>
            </span>
        </div>
        <pre class="crypto-result-body" id="cryptoResultBody"></pre>
    </div>
</div>
</div>
<div class="view" id="view-priceconfig">
    <iframe class="lookup-frame" src="/priceconfig" title="计价配置查询"></iframe>
</div>

</main>
</div><!-- /layout -->

<!-- 接口详情抽屉 -->
<div class="drawer-overlay" id="drawerOverlay" onclick="closeDrawer()"></div>
<aside class="drawer" id="drawer">
    <div class="drawer-head">
        <span class="drawer-title" id="drawerTitle">接口详情</span>
        <button class="drawer-close" onclick="closeDrawer()" aria-label="关闭">×</button>
    </div>
    <div class="drawer-body" id="drawerBody"></div>
</aside>

<script>
let uploadedRawText = null;
let uploadedFileName = '';
let swaggerRawText = null;
let swaggerFileName = '';
let activeTab = 'impact';   // impact / manual / swagger
let analysisResult = null;
let lastDetails = [];       // 覆盖明细缓存，供筛选重绘
let currentFilter = 'all';  // all / covered / nocase / nomatch
let execScenarioIds = [];
let execResult = null;
let envProjects = [];   // [{project_id, project_name, default_env_id, environments: [{id, name}]}]

// 拖拽上传
const uploadArea = document.getElementById('uploadArea');
uploadArea.addEventListener('dragover', e => { e.preventDefault(); uploadArea.classList.add('dragover'); });
uploadArea.addEventListener('dragleave', () => uploadArea.classList.remove('dragover'));
uploadArea.addEventListener('drop', e => {
    e.preventDefault(); uploadArea.classList.remove('dragover');
    if (e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
});

const swaggerUploadArea = document.getElementById('swaggerUploadArea');
swaggerUploadArea.addEventListener('dragover', e => { e.preventDefault(); swaggerUploadArea.classList.add('dragover'); });
swaggerUploadArea.addEventListener('dragleave', () => swaggerUploadArea.classList.remove('dragover'));
swaggerUploadArea.addEventListener('drop', e => {
    e.preventDefault(); swaggerUploadArea.classList.remove('dragover');
    if (e.dataTransfer.files.length) handleSwaggerFile(e.dataTransfer.files[0]);
});

document.getElementById('manualInput').addEventListener('input', updateAnalyzeBtn);

function switchTab(name) {
    activeTab = name;
    ['impact', 'manual', 'swagger'].forEach(t => {
        document.getElementById('tab-' + t).classList.toggle('active', t === name);
        document.getElementById('panel-' + t).classList.toggle('active', t === name);
    });
    updateAnalyzeBtn();
}

function updateAnalyzeBtn() {
    let ready = false;
    if (activeTab === 'impact') ready = !!uploadedRawText;
    else if (activeTab === 'manual') ready = (document.getElementById('manualInput').value || '').trim().length > 0;
    else if (activeTab === 'swagger') ready = !!swaggerRawText;
    document.getElementById('analyzeBtn').disabled = !ready;
}

function toggleConfig() {
    document.getElementById('configPanel').classList.toggle('visible');
}

function loadConfig() {
    fetch('/api/config').then(r => r.json()).then(data => {
        document.getElementById('baseUrl').value = data.baseUrl || '';
        document.getElementById('projectId').value = data.projectId || '';
        document.getElementById('accessKey').value = data.accessKey || '';
        document.getElementById('secretKey').value = data.secretKey || '';
        document.getElementById('resourcePoolId').value = data.resourcePoolId || '';
    }).catch(() => {});
}

function saveConfig() {
    const config = {
        baseUrl: document.getElementById('baseUrl').value,
        projectId: document.getElementById('projectId').value,
        accessKey: document.getElementById('accessKey').value,
        secretKey: document.getElementById('secretKey').value,
        resourcePoolId: document.getElementById('resourcePoolId').value,
    };
    fetch('/api/config', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(config) })
        .then(r => r.json()).then(d => { alert(d.message || '已保存'); })
        .catch(e => alert('保存失败: ' + e));
}

function handleFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.json')) {
        showError('请上传 .json 格式的文件');
        return;
    }
    const reader = new FileReader();
    reader.onload = e => {
        uploadedRawText = e.target.result;
        uploadedFileName = file.name;
        document.getElementById('fileName').textContent = '✓ ' + file.name;
        uploadArea.classList.add('has-file');
        document.getElementById('errorMsg').classList.remove('visible');
        updateAnalyzeBtn();
    };
    reader.readAsText(file);
}

function handleSwaggerFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.json')) {
        showError('请上传 .json 格式的 Swagger 文档');
        return;
    }
    const reader = new FileReader();
    reader.onload = e => {
        swaggerRawText = e.target.result;
        swaggerFileName = file.name;
        document.getElementById('swaggerFileName').textContent = '✓ ' + file.name;
        swaggerUploadArea.classList.add('has-file');
        document.getElementById('errorMsg').classList.remove('visible');
        updateAnalyzeBtn();
    };
    reader.readAsText(file);
}

function startAnalysis() {
    const config = {
        baseUrl: document.getElementById('baseUrl').value,
        projectId: document.getElementById('projectId').value,
        accessKey: document.getElementById('accessKey').value,
        secretKey: document.getElementById('secretKey').value,
    };

    let url = '';
    let body = null;

    if (activeTab === 'impact') {
        if (!uploadedRawText) return;
        let report;
        try {
            report = JSON.parse(uploadedRawText);
        } catch (err) {
            showError('请上传正确的代码探查分析结果（JSON 解析失败：' + err.message + '）');
            return;
        }
        if (!report || typeof report !== 'object' || Array.isArray(report)) {
            showError('请上传正确的代码探查分析结果（内容不是有效的 JSON 对象）');
            return;
        }
        if (!Array.isArray(report.affected_interfaces)) {
            showError('请上传正确的代码探查分析结果（缺少 affected_interfaces 字段）');
            return;
        }
        url = '/api/analyze';
        body = { report: report, config: config };

    } else if (activeTab === 'manual') {
        const text = document.getElementById('manualInput').value;
        if (!text.trim()) return;
        url = '/api/analyze-endpoints';
        body = { text: text, config: config };

    } else { // swagger
        if (!swaggerRawText) return;
        url = '/api/analyze-swagger';
        body = { text: swaggerRawText, fileName: swaggerFileName, config: config };
    }

    document.getElementById('resultSection').classList.remove('visible');
    document.getElementById('errorMsg').classList.remove('visible');
    document.getElementById('analyzeBtn').disabled = true;
    showProgress(0, '正在提交分析任务...');

    fetch(url, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body),
    })
    .then(r => r.json())
    .then(data => {
        if (!data.success) {
            hideProgress();
            updateAnalyzeBtn();
            showError(data.error || '分析失败');
            return;
        }
        pollProgress();
    })
    .catch(e => {
        hideProgress();
        updateAnalyzeBtn();
        showError('请求失败: ' + e.message);
    });
}

function pollProgress() {
    fetch('/api/progress')
        .then(r => r.json())
        .then(st => {
            if (st.status === 'running') {
                updateProgress(st.progress || 0, st.message || '分析中...');
                setTimeout(pollProgress, 500);
            } else if (st.status === 'done') {
                updateProgress(100, '分析完成');
                setTimeout(() => {
                    hideProgress();
                    updateAnalyzeBtn();
                    analysisResult = st.report;
                    renderResults(st.report);
                }, 400);
            } else if (st.status === 'error') {
                hideProgress();
                updateAnalyzeBtn();
                showError(st.error || '分析失败');
            } else {
                setTimeout(pollProgress, 500);
            }
        })
        .catch(() => { setTimeout(pollProgress, 1000); });
}

function showProgress(percent, text) {
    document.getElementById('progressSection').classList.add('visible');
    updateProgress(percent, text);
}

function updateProgress(percent, text) {
    document.getElementById('progressFill').style.width = percent + '%';
    document.getElementById('progressText').textContent = percent + '% · ' + text;
}

function hideProgress() {
    document.getElementById('progressSection').classList.remove('visible');
}

function showError(msg) {
    const el = document.getElementById('errorMsg');
    el.textContent = msg;
    el.classList.add('visible');
}

function bucketOf(d) {
    if (d.trash) return 'trash';
    if (!d.matched) return 'nomatch';
    if (d.covered || d.external_only) return 'covered';
    return 'nocase';
}

function applyFilter(name) {
    currentFilter = name;
    const btns = document.querySelectorAll('#filterBar .filter-btn');
    btns.forEach(b => b.classList.remove('active'));
    const map = { all: 0, covered: 1, nocase: 2, trash: 3, nomatch: 4 };
    if (btns[map[name]]) btns[map[name]].classList.add('active');
    renderTable(lastDetails);
}

function escHtml(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function renderTable(details) {
    const tbody = document.getElementById('resultTable');
    tbody.innerHTML = '';
    (details || []).forEach(d => {
        if (currentFilter !== 'all' && bucketOf(d) !== currentFilter) return;

        let badge = '';
        if (d.trash) badge = '<span class="badge badge-trash">已废弃</span>';
        else if (!d.matched) badge = '<span class="badge badge-nomatch">未匹配</span>';
        else if (d.covered) badge = '<span class="badge badge-covered">已覆盖</span>';
        else if (d.external_only) badge = '<span class="badge badge-external">外部覆盖</span>';
        else badge = '<span class="badge badge-uncovered">未覆盖</span>';

        // 同路径重复定义标签：悬停展示各定义编号、名称和各自的当前项目用例数
        let dupTag = '';
        if (d.matched && (d.matched_definition_count || 0) > 1) {
            const tip = (d.matched_definitions || []).map(m =>
                escHtml(m.num || m.id) + ' ' + escHtml(m.name) +
                '（当前项目用例 ' + (m.current_scenario_count || 0) + ' 个）'
            ).join('\\n');
            dupTag = '<span class="dup-tag" title="' + tip + '">同路径 ' +
                d.matched_definition_count + ' 个定义</span>';
        }

        // 按项目分组展示场景用例编号：当前项目在前不带前缀，外部项目橙色标注
        const scenarios = (d.scenarios_by_project || []).map(g => {
            const nums = (g.nums || []).join('、');
            return g.is_current ? nums : '<span class="ext-proj">[' + g.project + '] ' + nums + '</span>';
        }).join('<br>') || '-';
        var epSeg = (d.endpoint || '').split('/').filter(Boolean).pop() || d.facade;
        tbody.innerHTML += '<tr><td>' + d.facade + '</td><td style="font-size:12px;word-break:break-all">' +
            d.endpoint + dupTag + '</td><td>' + badge + '</td><td class="scenario-list">' + scenarios + '</td><td><button class="lookup-btn" data-q="' + escHtml(epSeg) + '" data-path="' + escHtml(d.endpoint || '') + '" data-fa="' + escHtml(d.facade || '') + '" onclick="toggleAnalysis(this)">查看分析</button></td></tr>';
    });
}

function renderResults(report) {
    const cov = report.coverage || {};
    document.getElementById('statTotal').textContent = cov.total_endpoints || 0;
    document.getElementById('statCovered').textContent = cov.covered_endpoints || 0;
    document.getElementById('statExternal').textContent = cov.external_only_endpoints || 0;
    document.getElementById('statUncovered').textContent = cov.uncovered_endpoints || 0;
    document.getElementById('statTrash').textContent = cov.trash_endpoints || 0;
    document.getElementById('statRate').textContent = cov.coverage_rate || '0%';

    lastDetails = cov.details || [];
    const counts = { all: lastDetails.length, covered: 0, nocase: 0, trash: 0, nomatch: 0 };
    lastDetails.forEach(d => { counts[bucketOf(d)] += 1; });
    document.getElementById('fCountAll').textContent = counts.all;
    document.getElementById('fCountCovered').textContent = counts.covered;
    document.getElementById('fCountNocase').textContent = counts.nocase;
    document.getElementById('fCountTrash').textContent = counts.trash;
    document.getElementById('fCountNomatch').textContent = counts.nomatch;
    currentFilter = 'all';
    const btns = document.querySelectorAll('#filterBar .filter-btn');
    btns.forEach((b, i) => b.classList.toggle('active', i === 0));
    renderTable(lastDetails);

    document.getElementById('resultSection').classList.add('visible');

    // 手动地址 / Swagger 入口仅做分析，隐藏批量执行卡片
    const source = report.source || 'impact';
    const execCard = document.getElementById('execCard');
    if (source === 'impact') {
        execCard.style.display = '';
    } else {
        execCard.style.display = 'none';
        return;
    }

    // 统计当前项目可执行场景（按场景 id 去重），展示批量执行入口
    const projectId = document.getElementById('projectId').value;
    const execIds = {};
    lastDetails.forEach(d => {
        (d.scenarios || []).forEach(s => {
            if (s.id && s.project_id && s.project_id === projectId) execIds[s.id] = true;
        });
    });
    execScenarioIds = Object.keys(execIds);
    document.getElementById('execScenarioCount').textContent = execScenarioIds.length;
    document.getElementById('execBtn').disabled = execScenarioIds.length === 0;
    document.getElementById('execResultSection').classList.remove('visible');
    document.getElementById('execProgressSection').classList.remove('visible');
    document.getElementById('execErrorMsg').classList.remove('visible');

    // 运行环境选择：有可执行场景时展示，凭据已填则自动加载环境列表
    const envSection = document.getElementById('envSelectSection');
    envProjects = [];
    if (execScenarioIds.length > 0) {
        envSection.style.display = 'block';
        document.getElementById('envSelectList').innerHTML = '';
        loadEnvOptions();
    } else {
        envSection.style.display = 'none';
    }
}

function downloadJSON() {
    if (!analysisResult) return;
    const blob = new Blob([JSON.stringify(analysisResult, null, 2)], {type: 'application/json'});
    downloadBlob(blob, 'impact-report-with-coverage.json');
}

function downloadMD() {
    if (!analysisResult) return;
    fetch('/api/report-md', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(analysisResult),
    })
    .then(r => r.text())
    .then(text => {
        const blob = new Blob([text], {type: 'text/markdown'});
        downloadBlob(blob, 'impact-report-with-coverage.md');
    });
}

function downloadBlob(blob, filename) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
}

// ============ 批量执行 ============

function currentConfig() {
    return {
        baseUrl: document.getElementById('baseUrl').value,
        projectId: document.getElementById('projectId').value,
        accessKey: document.getElementById('accessKey').value,
        secretKey: document.getElementById('secretKey').value,
        resourcePoolId: document.getElementById('resourcePoolId').value,
    };
}

function loadEnvOptions() {
    if (!analysisResult || execScenarioIds.length === 0) return;
    const cfg = currentConfig();
    if (!cfg.accessKey || !cfg.secretKey) {
        document.getElementById('envSelectList').innerHTML =
            '<div style="color:#999;font-size:12px;">请先在配置中填写 AccessKey / SecretKey 后加载环境列表</div>';
        return;
    }
    document.getElementById('envSelectList').innerHTML =
        '<div style="color:#666;font-size:12px;">正在加载关联项目的环境列表...</div>';
    fetch('/api/env-options', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ report: analysisResult, config: cfg }),
    })
    .then(r => r.json())
    .then(data => {
        if (!data.success) {
            document.getElementById('envSelectList').innerHTML =
                '<div style="color:#d93026;font-size:12px;">环境列表加载失败: ' + (data.error || '未知错误') + '</div>';
            return;
        }
        envProjects = data.projects || [];
        renderEnvSelects();
    })
    .catch(e => {
        document.getElementById('envSelectList').innerHTML =
            '<div style="color:#d93026;font-size:12px;">环境列表加载失败: ' + e.message + '</div>';
    });
}

function renderEnvSelects() {
    const box = document.getElementById('envSelectList');
    if (!envProjects.length) {
        box.innerHTML = '<div style="color:#999;font-size:12px;">未查询到关联项目的环境信息，将使用场景自身配置的环境执行。</div>';
        return;
    }
    box.innerHTML = envProjects.map(p => {
        const options = '<option value="">场景自身环境</option>' + (p.environments || []).map(e =>
            '<option value="' + e.id + '"' + (e.id === p.default_env_id ? ' selected' : '') + '>' +
            e.name + (e.id === p.default_env_id ? '（默认）' : '') + '</option>'
        ).join('');
        return '<div style="display:flex;align-items:center;margin-bottom:8px;">' +
            '<span style="min-width:200px;font-size:13px;color:#333;">' + (p.project_name || p.project_id) + '</span>' +
            '<select class="env-select" data-pid="' + p.project_id + '" data-pname="' + (p.project_name || p.project_id) + '"' +
            ' style="flex:1;max-width:360px;padding:6px 8px;border:1px solid #d9d9d9;border-radius:4px;font-size:13px;">' +
            options + '</select></div>';
    }).join('') +
    '<div style="color:#999;font-size:12px;margin-top:4px;">不选择时按场景自身配置的环境执行；选择后该项目下的场景统一使用所选环境。</div>';
}

function startExecution() {
    if (!analysisResult || execScenarioIds.length === 0) return;

    // 收集手动选择的环境（仅选中具体环境的项生效）
    const envMap = {};
    const envMapNames = {};
    document.querySelectorAll('.env-select').forEach(sel => {
        if (!sel.value) return;
        envMap[sel.getAttribute('data-pid')] = sel.value;
        envMapNames[sel.getAttribute('data-pid')] = {
            project_name: sel.getAttribute('data-pname') || sel.getAttribute('data-pid'),
            env_name: sel.options[sel.selectedIndex].text.replace('（默认）', ''),
        };
    });
    const envDesc = Object.keys(envMap).length > 0
        ? Object.keys(envMap).map(pid => envMapNames[pid].project_name + ' → ' + envMapNames[pid].env_name).join('；')
        : '场景自身配置的环境';
    if (!confirm('确认批量执行 ' + execScenarioIds.length + ' 个场景用例？\\n运行环境：' + envDesc + '\\n失败不重试。')) return;

    document.getElementById('execBtn').disabled = true;
    document.getElementById('execResultSection').classList.remove('visible');
    document.getElementById('execErrorMsg').classList.remove('visible');
    document.getElementById('execProgressSection').classList.add('visible');
    updateExecProgress(0, '正在提交执行任务...');

    fetch('/api/run-scenarios', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ report: analysisResult, config: currentConfig(), envMap: envMap, envMapNames: envMapNames }),
    })
    .then(r => r.json())
    .then(data => {
        if (!data.success) {
            document.getElementById('execProgressSection').classList.remove('visible');
            document.getElementById('execBtn').disabled = false;
            showExecError(data.error || '批量执行失败');
            return;
        }
        pollExecProgress();
    })
    .catch(e => {
        document.getElementById('execProgressSection').classList.remove('visible');
        document.getElementById('execBtn').disabled = false;
        showExecError('请求失败: ' + e.message);
    });
}

function pollExecProgress() {
    fetch('/api/exec-progress')
        .then(r => r.json())
        .then(st => {
            if (st.status === 'running') {
                updateExecProgress(st.progress || 0, st.message || '执行中...');
                setTimeout(pollExecProgress, 1000);
            } else if (st.status === 'done') {
                updateExecProgress(100, '批量执行完成');
                setTimeout(() => {
                    document.getElementById('execProgressSection').classList.remove('visible');
                    document.getElementById('execBtn').disabled = false;
                    execResult = st.execution;
                    renderExecResults(st.execution);
                }, 400);
            } else if (st.status === 'error') {
                document.getElementById('execProgressSection').classList.remove('visible');
                document.getElementById('execBtn').disabled = false;
                showExecError(st.error || '批量执行失败');
            } else {
                setTimeout(pollExecProgress, 1000);
            }
        })
        .catch(() => setTimeout(pollExecProgress, 2000));
}

function updateExecProgress(percent, text) {
    document.getElementById('execProgressFill').style.width = percent + '%';
    document.getElementById('execProgressText').textContent = percent + '% · ' + text;
}

function showExecError(msg) {
    const el = document.getElementById('execErrorMsg');
    el.textContent = msg;
    el.classList.add('visible');
}

function renderExecResults(execution) {
    if (!execution) return;
    document.getElementById('execStatTotal').textContent = execution.total_scenarios || 0;
    document.getElementById('execStatSuccess').textContent = execution.success || 0;
    document.getElementById('execStatError').textContent = execution.error || 0;
    document.getElementById('execStatTimeout').textContent = execution.timeout || 0;
    document.getElementById('execStatSubmitFailed').textContent = execution.submit_failed || 0;
    document.getElementById('execStatRate').textContent = execution.success_rate || '0%';

    // MS 集合报告信息
    const setDiv = document.getElementById('execSetReports');
    const setReports = execution.set_reports || [];
    if (setReports.length > 0) {
        setDiv.innerHTML = setReports.map(r =>
            '📋 MS 集合报告：<b>' + r.name + '</b>（报告ID: ' + r.report_id +
            '，场景数 ' + (r.scenario_ids || []).length + '，结果 ' + (r.status || '-') + '）' +
            (r.share_url ? ' <a href="' + r.share_url + '" target="_blank" style="color:#1677ff;">查看报告</a>' : '')
        ).join('<br>');
        setDiv.style.display = 'block';
    } else {
        setDiv.style.display = 'none';
    }

    const tbody = document.getElementById('execResultTable');
    tbody.innerHTML = '';
    (execution.details || []).forEach(d => {
        let badge;
        if (d.status === 'Success') badge = '<span class="badge badge-covered">成功</span>';
        else if (d.status === 'ERROR' || d.status === 'FAKE_ERROR' || d.status === 'STOPPED')
            badge = '<span class="badge badge-uncovered">失败</span>';
        else if (d.status === 'TIMEOUT') badge = '<span class="badge badge-nomatch">超时</span>';
        else badge = '<span class="badge badge-nomatch">' + d.status + '</span>';
        const eps = (d.endpoints || []).join('<br>') || '-';
        tbody.innerHTML += '<tr>' +
            '<td>' + (d.num || '-') + '</td>' +
            '<td>' + (d.name || '-') + '</td>' +
            '<td>' + badge + '</td>' +
            '<td style="font-size:12px;word-break:break-all">' + eps + '</td>' +
            '<td style="font-size:12px;word-break:break-all">' + (d.error_message || '-') + '</td>' +
            '</tr>';
    });
    document.getElementById('execResultSection').classList.add('visible');
}

function downloadExecMD() {
    if (!execResult) return;
    fetch('/api/exec-report-md', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: '{}',
    })
    .then(r => r.text())
    .then(text => {
        const blob = new Blob([text], {type: 'text/markdown'});
        downloadBlob(blob, 'ms-batch-execution-report.md');
    });
}

/* ===== 工作台导航切换 ===== */
function switchNav(name) {
    document.getElementById('nav-coverage').classList.toggle('active', name === 'coverage');
    document.getElementById('nav-lookup').classList.toggle('active', name === 'lookup');
    document.getElementById('nav-toolbox').classList.toggle('active', name === 'toolbox');
    document.getElementById('nav-timestamp').classList.toggle('active', name === 'timestamp');
    document.getElementById('nav-field').classList.toggle('active', name === 'field');
    document.getElementById('nav-crypto').classList.toggle('active', name === 'crypto');
    document.getElementById('nav-priceconfig').classList.toggle('active', name === 'priceconfig');
    document.getElementById('view-coverage').classList.toggle('active', name === 'coverage');
    document.getElementById('view-lookup').classList.toggle('active', name === 'lookup');
    document.getElementById('view-toolbox').classList.toggle('active', name === 'toolbox');
    document.getElementById('view-timestamp').classList.toggle('active', name === 'timestamp');
    document.getElementById('view-field').classList.toggle('active', name === 'field');
    document.getElementById('view-crypto').classList.toggle('active', name === 'crypto');
    document.getElementById('view-priceconfig').classList.toggle('active', name === 'priceconfig');
    // 工具箱 iframe 按需加载：首次切进来才请求，之后保留状态
    if (name === 'toolbox') {
        var tf = document.getElementById('toolboxFrame');
        if (tf && !tf.getAttribute('src')) tf.setAttribute('src', tf.getAttribute('data-src'));
    }
    if (name === 'timestamp') {
        var tf = document.getElementById('timestampFrame');
        if (tf && !tf.getAttribute('src')) tf.setAttribute('src', tf.getAttribute('data-src'));
    }
    if (name === 'field') {
        var ff = document.getElementById('fieldFrame');
        if (ff && !ff.getAttribute('src')) ff.setAttribute('src', ff.getAttribute('data-src'));
    }
    // 用 hash 记录当前视图：刷新后仍停在同一视图，且不会被服务端路由截走
    try {
        history.replaceState(null, '', name === 'coverage' ? location.pathname : '#' + name);
    } catch (e) {}
}

/* 打开时按 hash 恢复视图（#lookup / #toolbox） */
(function initNavFromHash() {
    var h = (location.hash || '').replace('#', '');
    if (h === 'lookup' || h === 'toolbox' || h === 'timestamp' || h === 'field' || h === 'crypto' || h === 'priceconfig') switchNav(h);
})();

/* ===== 接口详情抽屉 ===== */
let drawerKey = null;   // 当前抽屉展示的接口标识
let drawerBtn = null;   // 当前触发抽屉的按钮

function toggleAnalysis(btn) {
    const q = btn.getAttribute('data-q') || '';
    const path = btn.getAttribute('data-path') || '';
    const key = path + '|' + q;

    // 已展开同一接口 → 收起
    if (drawerKey === key && document.getElementById('drawer').classList.contains('visible')) {
        closeDrawer();
        return;
    }

    drawerBtn = btn;
    drawerKey = key;
    openDrawer(q, path);
}

function openDrawer(q, path) {
    const drawer = document.getElementById('drawer');
    const overlay = document.getElementById('drawerOverlay');
    const body = document.getElementById('drawerBody');
    document.getElementById('drawerTitle').textContent = '接口详情';
    body.innerHTML = '<div class="detail-loading">正在加载接口分析…</div>';
    drawer.classList.add('visible');
    overlay.classList.add('visible');
    setBtnCollapse(true);

    const params = new URLSearchParams({ q: q, path: path });
    fetch('/api/lookup-detail?' + params.toString())
        .then(r => r.json())
        .then(data => {
            if (!data.ok) {
                body.innerHTML = '<div class="detail-empty">' + escHtml(data.message || '未找到匹配接口') + '</div>';
                return;
            }
            document.getElementById('drawerTitle').textContent = (data.api.cnName || data.api.name || '接口详情');
            body.innerHTML = buildDetailHtml(data);
        })
        .catch(e => {
            body.innerHTML = '<div class="detail-empty">加载失败：' + escHtml(String(e)) + '</div>';
        });
}

function closeDrawer() {
    document.getElementById('drawer').classList.remove('visible');
    document.getElementById('drawerOverlay').classList.remove('visible');
    setBtnCollapse(false);
    drawerKey = null;
    drawerBtn = null;
}

function setBtnCollapse(collapsed) {
    if (drawerBtn) {
        drawerBtn.textContent = collapsed ? '点击收起' : '查看分析';
        drawerBtn.classList.toggle('collapse', collapsed);
    }
}

document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && document.getElementById('drawer').classList.contains('visible')) closeDrawer();
});

function buildDetailHtml(data) {
    const a = data.api, s = data.service, f = data.facade;
    const mb = (a.method || '').toUpperCase();
    const badgeCls = 'm-' + (['POST','GET','PUT','DELETE'].indexOf(mb) >= 0 ? mb : 'OTHER');

    let html = '<div class="detail-head-cn"><span class="m-badge ' + badgeCls + '">' + mb + '</span>' + escHtml(a.cnName || '') + '</div>';
    html += '<div class="detail-head-en">' + escHtml(a.name || '') + '</div>';
    html += '<div class="detail-path">' + escHtml(a.path || '') + '</div>';
    html += '<div class="detail-meta">';
    html += '<span class="tag"><b>服务</b> ' + escHtml(s.displayName || s.name || '') + '</span>';
    if (f.module) html += '<span class="tag"><b>模块</b> ' + escHtml(f.module) + '</span>';
    html += '<span class="tag"><b>Facade</b> ' + escHtml(f.name || '') + '</span>';
    if (a.caller) html += '<span class="tag"><b>调用方</b> ' + escHtml(a.caller) + '</span>';
    html += '</div>';

    if (a.callChain) html += detailSec('调用链', '<pre>' + escHtml(a.callChain) + '</pre>');
    if (a.requestParams && a.requestParams.length > 1) html += detailSec('请求参数', detailTable(a.requestParams, 'param'));
    if (a.testCases && a.testCases.length > 1) html += detailSec('建议用例', detailTable(a.testCases, 'case'));
    if (a.involvedTables && a.involvedTables.length > 1) html += detailSec('涉及表', detailTable(a.involvedTables, 'table'));
    if (a.businessLogic) html += detailSec('业务逻辑', detailLogic(a.businessLogic));
    if (a.assertSqls && a.assertSqls.length) {
        let sqlHtml = '';
        a.assertSqls.forEach(x => {
            if (x.case) sqlHtml += '<div class="sql-case">' + escHtml(x.case) + '</div>';
            sqlHtml += '<pre>' + escHtml(x.sql || '') + '</pre>';
        });
        html += detailSec('测试断言 SQL', sqlHtml);
    } else if (a.assertSql) {
        html += detailSec('测试断言 SQL', '<pre>' + escHtml(a.assertSql) + '</pre>');
    }
    if (a.errorScenarios && a.errorScenarios.length > 1) html += detailSec('参数校验失败场景', detailTable(a.errorScenarios, 'error'));
    if (a.responseExample) html += detailSec('响应体示例', '<pre>' + escHtml(a.responseExample) + '</pre>');

    return html;
}

function detailSec(title, body) {
    return '<details class="detail-sec" open><summary>' + escHtml(title) + '</summary><div class="detail-sec-body">' + body + '</div></details>';
}

function detailTable(rows, type) {
    if (!rows.length) return '';
    const head = rows[0];
    const bodyRows = rows.slice(1);
    let html = '<table><thead><tr>';
    head.forEach(h => { html += '<th>' + escHtml(h) + '</th>'; });
    html += '</tr></thead><tbody>';
    bodyRows.forEach(row => {
        html += '<tr>';
        row.forEach(cell => {
            const c = String(cell == null ? '' : cell);
            if (type === 'error' && /^-[0-9]/.test(c.trim())) {
                html += '<td class="err-code">' + escHtml(c) + '</td>';
            } else {
                html += '<td>' + escHtml(c) + '</td>';
            }
        });
        html += '</tr>';
    });
    html += '</tbody></table>';
    return html;
}

function detailLogic(text) {
    const lines = String(text || '').split('\\n');
    const hasList = lines.some(l => /^[ \t]*[-*][ \t]+/.test(l) || /^[ \t]*[0-9]+[.、][ \t]*/.test(l));
    if (!hasList) return '<div class="logic-text">' + escHtml(text) + '</div>';
    let html = '<ul class="logic-list">';
    let buf = [];
    function flush() { if (buf.length) { html += '<li>' + buf.join('<br>') + '</li>'; buf = []; } }
    lines.forEach(l => {
        if (/^[ \t]*[-*][ \t]+/.test(l)) { flush(); buf.push(escHtml(l.replace(/^[ \t]*[-*][ \t]+/, ''))); }
        else if (l.trim()) { buf.push(escHtml(l)); }
        else { flush(); }
    });
    flush();
    html += '</ul>';
    return html;
}

/* ===== 加解密工具 ===== */
let cryptoMode = 'encrypt';   // encrypt / decrypt
let cryptoRawResult = '';
let cryptoFmtResult = '';
let cryptoShowFmt = true;

function initCrypto() {
    const encBtn = document.getElementById('cryptoModeEnc');
    const decBtn = document.getElementById('cryptoModeDec');
    function setMode(m) {
        cryptoMode = m;
        encBtn.classList.toggle('active', m === 'encrypt');
        decBtn.classList.toggle('active', m === 'decrypt');
        document.getElementById('cryptoContentLabel').textContent = (m === 'encrypt') ? '待加密内容' : '待解密内容（密文）';
    }
    encBtn.addEventListener('click', () => setMode('encrypt'));
    decBtn.addEventListener('click', () => setMode('decrypt'));

    document.getElementById('cryptoEndpoint').addEventListener('change', (e) => {
        const ep = e.target.value;
        const label = document.getElementById('cryptoKeyLabel');
        if (ep === 'app') label.textContent = '密钥（keyValue）';
        else if (ep === 'dh5' || ep === 'uh5' || ep === 'openapi') label.textContent = '密钥（t，取后8位）';
        else label.textContent = '密钥（token）';
    });

    document.getElementById('cryptoRun').addEventListener('click', runCrypto);
    document.getElementById('cryptoClear').addEventListener('click', clearCrypto);
    document.getElementById('cryptoCopy').addEventListener('click', copyCryptoResult);
    document.getElementById('cryptoToggle').addEventListener('click', toggleCryptoFormat);
}

async function runCrypto() {
    const endpoint = document.getElementById('cryptoEndpoint').value;
    const key = document.getElementById('cryptoKey').value.trim();
    const content = document.getElementById('cryptoContent').value;
    const runBtn = document.getElementById('cryptoRun');
    if (!content) { showCryptoError('请输入内容'); return; }
    runBtn.disabled = true; runBtn.textContent = '执行中...';
    try {
        const resp = await fetch('/api/crypto', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({endpoint, action: cryptoMode, key, content})
        });
        const data = await resp.json();
        if (data.ok) showCryptoResult(data.result, cryptoMode === 'decrypt');
        else showCryptoError(data.message || '执行失败');
    } catch (e) {
        showCryptoError('请求失败: ' + e.message);
    } finally {
        runBtn.disabled = false; runBtn.textContent = '执行';
    }
}

function formatCrypto(text, isDecrypt) {
    if (isDecrypt) {
        // 1. 纯 JSON：整体缩进格式化
        try {
            const obj = JSON.parse(text);
            return {type: 'json', text: JSON.stringify(obj, null, 2)};
        } catch (e) {}
        // 2. 先做一次 URL 解码（若含 %xx 编码），便于后续识别 query string
        let decoded = text;
        try {
            const d = decodeURIComponent(text);
            if (d !== text) decoded = d;
        } catch (e) {}
        // 3. query string（key=value&key=value...）：按 & 换行，嵌套字典/数组值缩进格式化
        if (isQueryString(decoded)) {
            return {type: 'query', text: formatQueryString(decoded)};
        }
        // 4. 仅 URL 解码（非 query string）
        if (decoded !== text) return {type: 'url', text: decoded};
    }
    return {type: 'plain', text};
}

// 仅在「& 后紧跟 标识符=」处拆分，避免误拆 value 内部的 &（如 URL 里的 query）
function splitQuery(s) {
    const parts = [];
    let last = 0;
    const re = /&(?=[A-Za-z_][A-Za-z0-9_]*=)/g;
    let m;
    while ((m = re.exec(s)) !== null) {
        parts.push(s.slice(last, m.index));
        last = m.index + 1;
    }
    parts.push(s.slice(last));
    return parts;
}

function isQueryString(s) {
    if (s.indexOf('\\n') >= 0 || s.indexOf('\\r') >= 0) return false;
    if (s.indexOf('=') < 0) return false;
    const parts = splitQuery(s);
    if (parts.length < 2) return false;
    let keyOk = 0;
    for (let i = 0; i < parts.length; i++) {
        const idx = parts[i].indexOf('=');
        if (idx < 0) continue;
        if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(parts[i].slice(0, idx))) keyOk++;
    }
    return keyOk >= Math.ceil(parts.length * 0.8);
}

function formatQueryString(s) {
    return splitQuery(s).map(function(seg) {
        const idx = seg.indexOf('=');
        if (idx < 0) return seg;
        const key = seg.slice(0, idx);
        let val = seg.slice(idx + 1);
        // value 先尝试 URL 解码
        try { val = decodeURIComponent(val); } catch (e) {}
        // value 若为字典/数组（JSON 对象），缩进格式化
        try {
            const p = JSON.parse(val);
            if (p !== null && typeof p === 'object') {
                val = JSON.stringify(p, null, 4);
            }
        } catch (e) {}
        return key + ' = ' + val;
    }).join('\\n');
}

function showCryptoResult(text, isDecrypt) {
    cryptoRawResult = text;
    const fmt = formatCrypto(text, isDecrypt);
    const hasFmt = fmt.type !== 'plain';
    cryptoFmtResult = hasFmt ? fmt.text : text;
    cryptoShowFmt = hasFmt;
    renderCryptoResult(hasFmt ? fmt.type : 'plain');
}

function renderCryptoResult(badgeType) {
    const card = document.getElementById('cryptoResultCard');
    const badge = document.getElementById('cryptoBadge');
    const body = document.getElementById('cryptoResultBody');
    const toggle = document.getElementById('cryptoToggle');
    card.style.display = 'block';
    badge.className = 'crypto-badge ' + badgeType;
    if (badgeType === 'json') {
        badge.textContent = cryptoShowFmt ? 'JSON 已格式化' : '原文';
        body.textContent = cryptoShowFmt ? cryptoFmtResult : cryptoRawResult;
        toggle.style.display = 'inline-flex';
        toggle.textContent = cryptoShowFmt ? '查看原样' : '查看格式化';
    } else if (badgeType === 'query') {
        badge.textContent = cryptoShowFmt ? '字段已格式化' : '原文';
        body.textContent = cryptoShowFmt ? cryptoFmtResult : cryptoRawResult;
        toggle.style.display = 'inline-flex';
        toggle.textContent = cryptoShowFmt ? '查看原样' : '查看格式化';
    } else if (badgeType === 'url') {
        badge.textContent = cryptoShowFmt ? 'URL 已解码' : '原文';
        body.textContent = cryptoShowFmt ? cryptoFmtResult : cryptoRawResult;
        toggle.style.display = 'inline-flex';
        toggle.textContent = cryptoShowFmt ? '查看原样' : '查看解码';
    } else {
        badge.textContent = '原文';
        body.textContent = cryptoRawResult;
        toggle.style.display = 'none';
    }
}

function toggleCryptoFormat() {
    cryptoShowFmt = !cryptoShowFmt;
    const badge = document.getElementById('cryptoBadge');
    let type = 'plain';
    if (badge.className.indexOf('json') >= 0) type = 'json';
    else if (badge.className.indexOf('query') >= 0) type = 'query';
    else if (badge.className.indexOf('url') >= 0) type = 'url';
    renderCryptoResult(type);
}

function showCryptoError(msg) {
    document.getElementById('cryptoResultCard').style.display = 'block';
    const badge = document.getElementById('cryptoBadge');
    badge.className = 'crypto-badge error';
    badge.textContent = '错误';
    document.getElementById('cryptoResultBody').textContent = msg;
    document.getElementById('cryptoToggle').style.display = 'none';
}

function clearCrypto() {
    document.getElementById('cryptoContent').value = '';
    document.getElementById('cryptoKey').value = '';
    document.getElementById('cryptoResultCard').style.display = 'none';
}

function copyCryptoResult() {
    const text = document.getElementById('cryptoResultBody').textContent;
    const btn = document.getElementById('cryptoCopy');
    const done = () => { const old = btn.textContent; btn.textContent = '已复制'; setTimeout(() => { btn.textContent = old; }, 1200); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
        fallbackCopy(text, done);
    }
}

function fallbackCopy(text, done) {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) {}
    document.body.removeChild(ta);
    done();
}

initCrypto();

// 页面加载时读取配置
loadConfig();
</script>
</body>
</html>"""


# ============================================================
# HTTP Handler
# ============================================================

class Handler(BaseHTTPRequestHandler):
    """本地 HTTP 服务处理器"""

    def log_message(self, format, *args):
        """简化日志输出"""
        print("  [HTTP] {}".format(args[0] if args else ""))

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_lookup(self):
        lookup_file = os.path.join(BASE_DIR, "lookup.html")
        try:
            with open(lookup_file, "r", encoding="utf-8") as f:
                self._send_html(f.read())
        except FileNotFoundError:
            self._send_html("<h2>接口速查台未部署</h2><p>缺少 lookup.html，请先在接口速查台目录运行 build.py 生成并同步。</p>")

    def _serve_toolbox(self):
        """字符串工具箱：优先读 sql-formatter 源文件（改完即生效），否则读同目录副本"""
        for path in (TOOLBOX_SOURCE, TOOLBOX_COPY):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    body = f.read().encode("utf-8")
                # 不缓存：源文件改动后 iframe 刷新即可看到最新版
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            except FileNotFoundError:
                continue
            except Exception as e:
                self._send_html(f"<h2>字符串工具箱读取失败</h2><p>{html_escape(str(e))}</p>")
                return
        self._send_html(
            "<h2>字符串工具箱未部署</h2>"
            "<p>缺少 <code>sql-formatter/index.html</code>，也未找到同目录 <code>toolbox.html</code>。</p>"
        )

    def _serve_field_extractor(self):
        # 字段提取工具：读取同目录 field-extractor.html（不缓存，改完即生效）
        fe_file = os.path.join(BASE_DIR, "field-extractor.html")
        try:
            with open(fe_file, "r", encoding="utf-8") as f:
                body = f.read().encode("utf-8")
        except FileNotFoundError:
            self._send_html("<h2>字段提取工具未部署</h2><p>缺少 field-extractor.html。</p>")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _serve_timestamp(self):
        # 时间戳查询工具：读取同目录 timestamp.html（不缓存，改完即生效）
        ts_file = TIMESTAMP_FILE
        try:
            with open(ts_file, "r", encoding="utf-8") as f:
                body = f.read().encode("utf-8")
        except FileNotFoundError:
            self._send_html("<h2>时间戳查询未部署</h2><p>缺少 timestamp.html。</p>")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _refresh_lookup(self):
        try:
            import subprocess
            wb_dir = LOOKUP_WORKBENCH_DIR
            if not os.path.isdir(wb_dir):
                return {"ok": False, "message": "接口速查台目录不存在: " + wb_dir}
            for script in ("parse.py", "build.py"):
                r = subprocess.run(
                    [sys.executable, script], cwd=wb_dir,
                    capture_output=True, text=True, timeout=300,
                )
                if r.returncode != 0:
                    detail = (r.stderr or r.stdout or "").strip()[-500:]
                    return {"ok": False, "message": "执行 %s 失败：%s" % (script, detail)}
            with open(os.path.join(wb_dir, "api_index.json"), encoding="utf-8") as f:
                stats = json.load(f).get("stats", {})
            return {"ok": True, "stats": stats, "message": "刷新成功，共 %s 个接口" % stats.get("apis", "?")}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def _lookup_detail(self, q, path):
        """按方法名/路径在接口索引中查找接口，返回完整详情"""
        try:
            idx_file = os.path.join(LOOKUP_WORKBENCH_DIR, "api_index.json")
            if not os.path.exists(idx_file):
                return {"ok": False, "message": "接口索引不存在，请先运行接口速查台 build.py 生成 api_index.json"}
            with open(idx_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            apis = []
            for s in data.get("services", []):
                for fc in s.get("facades", []):
                    for a in fc.get("apis", []):
                        apis.append({"api": a, "service": s, "facade": fc})

            ql = (q or "").strip().lower()
            pl = (path or "").strip().lower()

            # 1) 完整路径精确匹配
            if pl:
                for it in apis:
                    if (it["api"].get("path") or "").strip().lower() == pl:
                        return self._format_lookup_detail(it)
            # 2) 方法名精确匹配
            if ql:
                for it in apis:
                    if (it["api"].get("name") or "").strip().lower() == ql:
                        return self._format_lookup_detail(it)
            # 3) 路径末段匹配方法名
            if ql:
                for it in apis:
                    seg = (it["api"].get("path") or "").strip().rstrip("/").split("/")[-1].lower()
                    if seg == ql:
                        return self._format_lookup_detail(it)
            # 4) 方法名包含（模糊）
            if ql:
                for it in apis:
                    if ql in (it["api"].get("name") or "").strip().lower():
                        return self._format_lookup_detail(it)
            # 5) 中文名包含
            if q:
                for it in apis:
                    if q in (it["api"].get("cnName") or ""):
                        return self._format_lookup_detail(it)
            return {"ok": False, "message": "未找到匹配接口：" + (q or path or "")}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def _format_lookup_detail(self, it):
        return {
            "ok": True,
            "api": it["api"],
            "service": {"name": it["service"].get("name", ""), "displayName": it["service"].get("displayName", "")},
            "facade": {"name": it["facade"].get("name", ""), "fullName": it["facade"].get("fullName", ""), "module": it["facade"].get("module", "")},
        }

    def _crypto(self, endpoint, action, key, content):
        """调用 encryptionplatform 的 Java CliMain 执行端侧加解密"""
        import subprocess
        if endpoint not in CRYPTO_ENDPOINTS:
            return {"ok": False, "message": "未知端类型: " + endpoint}
        if action not in ("encrypt", "decrypt"):
            return {"ok": False, "message": "未知操作: " + action}
        if not os.path.isdir(CRYPTO_CLASSES) or not os.path.isdir(CRYPTO_LIB):
            return {"ok": False, "message": "加解密代码库未就绪（缺少编译产物或依赖），请先在 D:\\encryptionplatform 下执行 mvn compile"}
        payload = json.dumps({
            "endpoint": endpoint, "action": action,
            "key": key or "", "content": content or "",
        }, ensure_ascii=False)
        try:
            proc = subprocess.run(
                ["java", "-cp", CRYPTO_CP, "com.uu.test.CliMain"],
                input=payload.encode("utf-8"),
                capture_output=True, timeout=30,
            )
        except FileNotFoundError:
            return {"ok": False, "message": "未找到 Java 运行环境，请确认 java 已加入 PATH"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": "加解密执行超时（30s）"}
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            return {"ok": False, "message": err or "加解密执行失败"}
        return {"ok": True, "result": proc.stdout.decode("utf-8", "replace")}

    def _serve_priceconfig(self):
        # 计价配置全景查询：读取同目录 priceconfig.html（不缓存，改完即生效）
        pc_file = os.path.join(BASE_DIR, "priceconfig.html")
        try:
            with open(pc_file, "r", encoding="utf-8") as f:
                body = f.read().encode("utf-8")
        except FileNotFoundError:
            self._send_html("<h2>计价配置查询未部署</h2><p>缺少 priceconfig.html。</p>")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _price_config_login(self, data):
        try:
            return priceconfig_aggregator.login(
                data.get("domain", ""), data.get("loginName", ""),
                data.get("password", ""), load_config().get("priceConfig"))
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def _price_config_query(self, data):
        try:
            return priceconfig_aggregator.query(data, load_config().get("priceConfig"))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _price_config_rule_detail(self, data):
        try:
            return priceconfig_aggregator.rule_detail(data, load_config().get("priceConfig"))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _price_config_rule_list(self, data):
        try:
            return priceconfig_aggregator.rule_list(data, load_config().get("priceConfig"))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length).decode("utf-8")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/" or path == "/index.html":
            self._send_html(HTML_PAGE)
        elif path == "/lookup" or path == "/lookup/":
            self._serve_lookup()
        elif path == "/toolbox" or path == "/toolbox/":
            self._serve_toolbox()
        elif path == "/timestamp" or path == "/timestamp/":
            self._serve_timestamp()
        elif path == "/field-extractor" or path == "/field-extractor/":
            self._serve_field_extractor()
        elif path == "/priceconfig" or path == "/priceconfig/":
            self._serve_priceconfig()
        elif path == "/api/lookup-detail":
            qs = parse_qs(urlparse(self.path).query)
            q = qs.get("q", [""])[0]
            p = qs.get("path", [""])[0]
            self._send_json(self._lookup_detail(q, p))
        elif path == "/api/config":
            config = load_config()
            # 不返回 secretKey 到前端（安全考虑，前端已有 input）
            self._send_json(config)
        elif path == "/api/progress":
            with TASK_LOCK:
                snapshot = {
                    "status": TASK_STATE["status"],
                    "progress": TASK_STATE["progress"],
                    "message": TASK_STATE["message"],
                    "error": TASK_STATE["error"],
                    "report": TASK_STATE["report"],
                }
            self._send_json(snapshot)
        elif path == "/api/exec-progress":
            with EXEC_LOCK:
                snapshot = {
                    "status": EXEC_STATE["status"],
                    "progress": EXEC_STATE["progress"],
                    "message": EXEC_STATE["message"],
                    "error": EXEC_STATE["error"],
                    "execution": EXEC_STATE["execution"],
                }
            self._send_json(snapshot)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/api/refresh":
            self._send_json(self._refresh_lookup())

        elif path == "/api/config":
            try:
                data = json.loads(self._read_body())
                save_config(data)
                self._send_json({"success": True, "message": "配置已保存"})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})

        elif path == "/api/analyze":
            try:
                payload = json.loads(self._read_body())
            except Exception:
                self._send_json({"success": False, "error": "请上传正确的代码探查分析结果（JSON 解析失败）"})
                return

            report = payload.get("report")
            config = payload.get("config") or {}

            err = validate_report(report)
            if err:
                self._send_json({"success": False, "error": err})
                return

            if not config.get("accessKey") or not config.get("secretKey"):
                self._send_json({"success": False, "error": "请先配置 Access Key 和 Secret Key"})
                return

            with TASK_LOCK:
                if TASK_STATE["status"] == "running":
                    self._send_json({"success": False, "error": "已有分析任务正在执行，请稍候"})
                    return
                TASK_STATE.update({
                    "status": "running",
                    "progress": 0,
                    "message": "准备中...",
                    "report": None,
                    "error": None,
                })

            print("\n[分析] 开始执行 MS 覆盖分析...")
            threading.Thread(target=_run_task, args=(report, config), daemon=True).start()
            self._send_json({"success": True, "started": True})

        elif path == "/api/analyze-endpoints":
            try:
                payload = json.loads(self._read_body())
            except Exception:
                self._send_json({"success": False, "error": "请求体 JSON 解析失败"})
                return

            config = payload.get("config") or {}
            if not config.get("accessKey") or not config.get("secretKey"):
                self._send_json({"success": False, "error": "请先配置 Access Key 和 Secret Key"})
                return

            items = parse_endpoint_text(payload.get("text", ""))
            if not items:
                self._send_json({"success": False, "error": "请输入至少一个接口地址"})
                return
            if len(items) > MAX_MANUAL_ENDPOINTS:
                self._send_json({"success": False,
                                 "error": "一次最多支持 {} 个接口地址（当前 {} 个）".format(
                                     MAX_MANUAL_ENDPOINTS, len(items))})
                return

            report = build_endpoints_report(items, "manual", "手动输入")
            err = _start_analysis_task(report, config)
            if err:
                self._send_json({"success": False, "error": err})
                return
            self._send_json({"success": True, "started": True, "endpointCount": len(items)})

        elif path == "/api/analyze-swagger":
            try:
                payload = json.loads(self._read_body())
            except Exception:
                self._send_json({"success": False, "error": "请求体 JSON 解析失败"})
                return

            config = payload.get("config") or {}
            if not config.get("accessKey") or not config.get("secretKey"):
                self._send_json({"success": False, "error": "请先配置 Access Key 和 Secret Key"})
                return

            try:
                items = parse_swagger_text(payload.get("text", ""))
            except ValueError as e:
                self._send_json({"success": False, "error": str(e)})
                return
            if len(items) > MAX_SWAGGER_ENDPOINTS:
                self._send_json({"success": False,
                                 "error": "Swagger 接口数超过上限 {}（当前 {} 个），请拆分文档".format(
                                     MAX_SWAGGER_ENDPOINTS, len(items))})
                return

            title = payload.get("fileName") or "swagger.json"
            report = build_endpoints_report(items, "swagger", title)
            err = _start_analysis_task(report, config)
            if err:
                self._send_json({"success": False, "error": err})
                return
            self._send_json({"success": True, "started": True, "endpointCount": len(items)})

        elif path == "/api/env-options":
            try:
                payload = json.loads(self._read_body())
            except Exception:
                self._send_json({"success": False, "error": "请求体 JSON 解析失败"})
                return

            report = payload.get("report")
            config = payload.get("config") or {}
            if not isinstance(report, dict) or not isinstance(report.get("coverage"), dict):
                self._send_json({"success": False, "error": "请先完成覆盖分析"})
                return
            if not config.get("accessKey") or not config.get("secretKey"):
                self._send_json({"success": False, "error": "请先配置 Access Key 和 Secret Key"})
                return
            try:
                projects = fetch_env_options(report, {"meterSphere": config})
                self._send_json({"success": True, "projects": projects})
            except Exception as e:
                self._send_json({"success": False, "error": "查询环境列表失败: {}".format(e)})

        elif path == "/api/run-scenarios":
            try:
                payload = json.loads(self._read_body())
            except Exception:
                self._send_json({"success": False, "error": "请求体 JSON 解析失败"})
                return

            report = payload.get("report")
            config = payload.get("config") or {}
            env_map = payload.get("envMap") or {}
            env_map_names = payload.get("envMapNames") or {}
            if not isinstance(env_map, dict):
                env_map = {}

            if not isinstance(report, dict) or not isinstance(report.get("coverage"), dict):
                self._send_json({"success": False, "error": "请先完成覆盖分析，再批量执行场景用例"})
                return
            if not config.get("accessKey") or not config.get("secretKey"):
                self._send_json({"success": False, "error": "请先配置 Access Key 和 Secret Key"})
                return

            scenarios, _ = collect_executable_scenarios(report, config.get("projectId", ""))
            if not scenarios:
                self._send_json({"success": False,
                                 "error": "覆盖分析结果中没有当前项目可执行的场景用例"})
                return

            with EXEC_LOCK:
                if EXEC_STATE["status"] == "running":
                    self._send_json({"success": False, "error": "已有批量执行任务正在进行，请稍候"})
                    return
                EXEC_STATE.update({
                    "status": "running",
                    "progress": 0,
                    "message": "准备中...",
                    "execution": None,
                    "error": None,
                })

            if env_map:
                print("\n[批量执行] 开始执行 {} 个场景用例（手动指定环境: {}）...".format(
                    len(scenarios), json.dumps(env_map, ensure_ascii=False)))
            else:
                print("\n[批量执行] 开始执行 {} 个场景用例（场景自身环境）...".format(len(scenarios)))
            threading.Thread(target=_run_exec_task,
                             args=(report, config, env_map, env_map_names),
                             daemon=True).start()
            self._send_json({"success": True, "started": True, "scenarioCount": len(scenarios)})

        elif path == "/api/exec-report-md":
            try:
                self._read_body()
                with EXEC_LOCK:
                    execution = EXEC_STATE["execution"]
                if not execution:
                    self._send_text("暂无批量执行结果，请先执行批量执行。")
                    return
                self._send_text(generate_execution_md(execution))
            except Exception as e:
                self._send_text("生成集合报告失败: {}".format(str(e)))

        elif path == "/api/report-md":
            try:
                report = json.loads(self._read_body())
                # 生成 MD 内容（写到临时字符串）
                import tempfile
                tmp_path = os.path.join(OUTPUT_DIR, "_tmp_report.md")
                os.makedirs(OUTPUT_DIR, exist_ok=True)
                generate_md_report(report, tmp_path)
                with open(tmp_path, "r", encoding="utf-8") as f:
                    md_content = f.read()
                os.remove(tmp_path)
                self._send_text(md_content)
            except Exception as e:
                self._send_text("生成报告失败: {}".format(str(e)))

        elif path == "/api/crypto":
            try:
                data = json.loads(self._read_body())
            except Exception:
                self._send_json({"ok": False, "message": "请求体 JSON 解析失败"})
                return
            self._send_json(self._crypto(
                data.get("endpoint", ""), data.get("action", ""),
                data.get("key", ""), data.get("content", ""),
            ))

        elif path == "/api/price-config/login":
            try:
                data = json.loads(self._read_body())
            except Exception:
                self._send_json({"ok": False, "message": "请求体 JSON 解析失败"})
                return
            self._send_json(self._price_config_login(data))

        elif path == "/api/price-config/query":
            try:
                data = json.loads(self._read_body())
            except Exception:
                self._send_json({"ok": False, "error": "请求体 JSON 解析失败"})
                return
            self._send_json(self._price_config_query(data))

        elif path == "/api/price-config/rule-detail":
            try:
                data = json.loads(self._read_body())
            except Exception:
                self._send_json({"ok": False, "error": "请求体 JSON 解析失败"})
                return
            self._send_json(self._price_config_rule_detail(data))

        elif path == "/api/price-config/rule-list":
            try:
                data = json.loads(self._read_body())
            except Exception:
                self._send_json({"ok": False, "error": "请求体 JSON 解析失败"})
                return
            self._send_json(self._price_config_rule_list(data))

        else:
            self.send_response(404)
            self.end_headers()


def main():
    port = 9527
    if "--port" in sys.argv:
        idx = sys.argv.index("--port")
        if idx + 1 < len(sys.argv):
            port = int(sys.argv[idx + 1])

    server_cls = ThreadingHTTPServer or HTTPServer
    server = server_cls(("0.0.0.0", port), Handler)
    print("=" * 50)
    print("  MS 场景用例覆盖分析工具")
    print("  访问地址: http://localhost:{}".format(port))
    print("  按 Ctrl+C 停止")
    print("=" * 50)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        server.server_close()


if __name__ == "__main__":
    main()
