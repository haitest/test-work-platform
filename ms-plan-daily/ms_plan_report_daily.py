#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MeterSphere 测试计划日报统计工具（零第三方依赖，Python 3.6+）

调用链路（MS v2.x）：
  1. POST /track/test/plan/report/list/{page}/{size}   按 createTime between 当天 查询测试计划报告
  2. 统计 status=SUCCESS / FAILED 数量
  3. GET  /track/test/plan/report/db/{reportId}        失败报告取 passRate / executeCount / scenarioFailureCases
  4. GET  /api/api/scenario/report/get/{reportId}      场景报告 content 树 DFS 找第一个 ERROR 叶子步骤
  5. GET  /api/api/scenario/report/get/step/detail/{stepId}  提取 responseCode/responseMessage/body.msg 作为失败原因

认证：个人 API Key（请求头 accessKey + signature）
  signature = Base64( AES/CBC/PKCS5Padding( "accessKey|毫秒时间戳", key=secretKey, IV=accessKey ) )
  服务端校验时间戳 +-30 分钟（源码 ApiKeyHandler.java）

定时任务自管理（Windows）：
  --schedule HH:MM   创建或更新每日定时任务（任务名 MS_PlanReportDaily，执行同目录 run_daily.bat）
  --show-task        查看定时任务状态
  --remove-task      删除定时任务
"""

import argparse
import base64
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

# 输出编码：交互终端用 UTF-8；重定向到文件（定时任务 run.log）用 GBK，
# 与 run_daily.bat 的 echo 行编码一致，保证记事本打开不乱码
try:
    if sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="gbk", errors="replace")
except Exception:
    pass

# ============================== 配置区 ==============================
BASE_URL = "http://metersphere.test.uupt.com:8081"
# 中台服务项目，可用 --project-id 覆盖
PROJECT_ID = "170dcb2c-26f5-4973-966c-bcf073775e6f"
ACCESS_KEY = "WImoSIRRmKecj0iW"
SECRET_KEY = "q5jgdjxz8jD78AMs"
# 钉钉群机器人 webhook（留空则跳过通知），关键字需同时出现在标题和正文
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=b52ee4e6f269860eefd1abe9fcc98b19aa6311e8e0db124ccf6a83ed539f5bcc"
DINGTALK_KEYWORD = "巡检结果"
MAX_REASON_LEN = 300      # 失败原因截断长度
TIMEOUT = 30              # HTTP 超时秒
# ====================================================================

TZ_CN = datetime.timezone(datetime.timedelta(hours=8))


# ======================= 纯 Python AES-128/192/256 =======================
def _gmul(a, b):
    p = 0
    while b:
        if b & 1:
            p ^= a
        b >>= 1
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
    return p


def _build_tables():
    sbox = [0] * 256
    inv = [0] * 256
    for i in range(1, 256):
        a = i
        e = 254
        r = 1
        while e:
            if e & 1:
                r = _gmul(r, a)
            a = _gmul(a, a)
            e >>= 1
        inv[i] = r
    for i in range(256):
        s = inv[i]
        b = s
        for _ in range(4):
            b = ((b << 1) | (b >> 7)) & 0xFF
            s ^= b
        sbox[i] = s ^ 0x63
    return sbox, inv


SBOX, SBOX_INV = _build_tables()
RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _sub_word(w):
    return [SBOX[x] for x in w]


def _rot_word(w):
    return w[1:] + w[:1]


def _key_expansion(key):
    nk = len(key) // 4
    nr = nk + 6
    w = []
    for i in range(nk):
        w.append(list(key[4 * i:4 * i + 4]))
    for i in range(nk, 4 * (nr + 1)):
        temp = list(w[i - 1])
        if i % nk == 0:
            temp = _sub_word(_rot_word(temp))
            temp[0] ^= RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            temp = _sub_word(temp)
        w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
    return w, nr


def _aes_encrypt_block(block, w, nr):
    s = [list(block[4 * c:4 * c + 4]) for c in range(4)]  # 列主序

    def add_round_key(rnd):
        for c in range(4):
            for rr in range(4):
                s[c][rr] ^= w[rnd * 4 + c][rr]

    def sub_bytes():
        for c in range(4):
            for rr in range(4):
                s[c][rr] = SBOX[s[c][rr]]

    def shift_rows():
        for rr in range(1, 4):
            col = [s[c][rr] for c in range(4)]
            col = col[rr:] + col[:rr]
            for c in range(4):
                s[c][rr] = col[c]

    def mix_columns():
        for c in range(4):
            a = list(s[c])
            s[c][0] = _gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3]
            s[c][1] = a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3]
            s[c][2] = a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3)
            s[c][3] = _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)

    add_round_key(0)
    for rnd in range(1, nr):
        sub_bytes()
        shift_rows()
        mix_columns()
        add_round_key(rnd)
    sub_bytes()
    shift_rows()
    add_round_key(nr)
    out = bytearray()
    for c in range(4):
        out.extend(s[c])
    return bytes(out)


def aes_cbc_encrypt_pkcs7(data, key, iv):
    if len(key) not in (16, 24, 32):
        raise ValueError("AES key length must be 16/24/32")
    if len(iv) != 16:
        raise ValueError("AES IV must be 16 bytes")
    w, nr = _key_expansion(bytes(key))
    pad = 16 - len(data) % 16
    data = bytes(data) + bytes([pad]) * pad
    prev = bytes(iv)
    out = bytearray()
    for i in range(0, len(data), 16):
        blk = bytes(a ^ b for a, b in zip(data[i:i + 16], prev))
        enc = _aes_encrypt_block(blk, w, nr)
        out.extend(enc)
        prev = enc
    return bytes(out)


def _aes_self_check():
    """NIST SP 800-38A CBC-AES128 标准向量自校验，失败即终止"""
    assert SBOX[0x00] == 0x63 and SBOX[0x01] == 0x7C and SBOX[0x53] == 0xED, "AES S-box self-check failed"
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    expect = bytes.fromhex("7649abac8119b246cee98e9b12e9197d")
    ct = aes_cbc_encrypt_pkcs7(pt, key, iv)
    assert ct[:16] == expect, "AES CBC self-check failed"


# ======================= 认证与 HTTP =======================
def auth_headers():
    ts = int(datetime.datetime.now(TZ_CN).timestamp() * 1000)
    plain = "%s|%d" % (ACCESS_KEY, ts)
    sig = base64.b64encode(aes_cbc_encrypt_pkcs7(
        plain.encode("utf-8"), SECRET_KEY.encode("utf-8"), ACCESS_KEY.encode("utf-8"))).decode("ascii")
    return {"accessKey": ACCESS_KEY, "signature": sig}


def http_json(method, url, payload=None):
    headers = auth_headers()
    headers["Accept"] = "application/json"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError("HTTP %s %s -> %s: %s" % (method, url, e.code, body[:200]))
    except urllib.error.URLError as e:
        raise RuntimeError("HTTP %s %s 连接失败: %s" % (method, url, e.reason))
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError("HTTP %s %s 返回非JSON: %s" % (method, url, body[:200]))


def check_resp(resp, where):
    if not isinstance(resp, dict) or not resp.get("success", True):
        raise RuntimeError("%s 返回失败: %s" % (where, str(resp.get("message") if isinstance(resp, dict) else resp)[:200]))
    return resp.get("data")


# ======================= 业务链路 =======================
def day_range_ms(date_str):
    d = datetime.datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=TZ_CN)
    start = int(d.timestamp() * 1000)
    return start, start + 86400000


def list_day_reports(date_str, project_id):
    start, end = day_range_ms(date_str)
    body = {
        "components": [],
        "filters": {},
        "orders": [],
        "projectId": project_id,
        "combine": {"createTime": {"operator": "between", "value": [start, end]}},
        "selectAll": False,
        "unSelectIds": [],
    }
    all_objs = []
    page, size = 1, 100
    while True:
        resp = http_json("POST", "%s/track/test/plan/report/list/%d/%d" % (BASE_URL, page, size), body)
        data = check_resp(resp, "测试计划报告列表")
        objs = (data or {}).get("listObject") or []
        all_objs.extend(objs)
        if len(objs) < size or page >= 50:
            break
        page += 1
    return all_objs


def get_report_db(report_id):
    resp = http_json("GET", "%s/track/test/plan/report/db/%s" % (BASE_URL, report_id))
    return check_resp(resp, "测试计划报告详情")


def get_project_name(project_id):
    try:
        resp = http_json("GET", "%s/api/project/get/%s" % (BASE_URL, project_id))
        return ((resp or {}).get("data") or {}).get("name") or project_id
    except Exception:
        return project_id


def generate_share_url(report_id):
    """为测试计划报告生成免登录分享链接（有效期由 MS 项目分享配置控制）"""
    try:
        resp = http_json("POST", "%s/track/share/generate/expired" % BASE_URL,
                         {"customData": report_id, "shareType": "PLAN_DB_REPORT", "lang": None})
        share_url = ((resp or {}).get("data") or {}).get("shareUrl") or ""
        if not share_url:
            return ""
        return "%s/track/share-plan-report%s" % (BASE_URL, share_url)
    except Exception as e:
        print("    生成分享链接失败: %s" % e)
        return ""


def find_first_error_step(content):
    """DFS 先序：type=scenario 只递归，取第一个 status=ERROR 的叶子步骤"""
    found = []

    def dfs(node):
        if found:
            return
        st = node.get("totalStatus")
        if not st and isinstance(node.get("value"), dict):
            st = node["value"].get("status")
        children = node.get("children") or []
        is_scenario = node.get("type") == "scenario"
        if st == "ERROR" and (not is_scenario or not children):
            found.append(node)
            return
        for ch in children:
            dfs(ch)

    for s in content.get("steps") or []:
        dfs(s)
    return found[0] if found else None


def extract_reason(detail):
    """step/detail 响应提取失败原因：responseCode/responseMessage/body.msg，回退断言"""
    d = detail or {}
    rr = d.get("responseResult") or {}
    rc = rr.get("responseCode")
    rm = str(rr.get("responseMessage") or "")
    if rm.startswith("Non HTTP response"):
        rm = rm.replace("Non HTTP response:", "").replace("Non HTTP response", "").strip()
    msg = ""
    body = rr.get("body")
    if body:
        try:
            bj = json.loads(body)
            if isinstance(bj, dict):
                msg = str(bj.get("msg") or bj.get("message") or "")
        except ValueError:
            pass
    parts = []
    if rc:
        parts.append("HTTP %s" % rc)
    if rm:
        parts.append(rm)
    reason = " ".join(parts)
    if msg:
        reason = ("%s | %s" % (reason, msg)) if reason else msg
    if not reason:
        for a in rr.get("assertions") or []:
            if not a.get("pass"):
                reason = "断言失败: %s %s" % (a.get("content") or "", a.get("message") or "")
                break
    return (reason.strip() or "未知（无响应内容）")[:MAX_REASON_LEN]


def drill_failed_case(case):
    """对单个失败场景用例：取场景报告 -> 首个ERROR步骤 -> 步骤明细原因"""
    out = {
        "caseName": case.get("name") or "-",
        "num": case.get("customNum") or case.get("num") or "-",
        "principal": case.get("principalName") or case.get("principal") or "-",
        "stepName": "-", "reason": "-",
    }
    rid = case.get("reportId")
    if not rid:
        out["reason"] = "无场景报告ID"
        return out
    try:
        resp = http_json("GET", "%s/api/api/scenario/report/get/%s" % (BASE_URL, rid))
        data = check_resp(resp, "场景报告")
        content = data.get("content")
        if isinstance(content, str):
            content = json.loads(content)
        node = find_first_error_step(content or {})
        if not node:
            out["reason"] = "未找到失败步骤（content.error=%s）" % str((content or {}).get("error"))[:100]
            return out
        out["stepName"] = node.get("label") or node.get("type") or "-"
        step_id = node.get("stepId")
        resp2 = http_json("GET", "%s/api/api/scenario/report/get/step/detail/%s" % (BASE_URL, step_id))
        d2 = check_resp(resp2, "步骤明细")
        out["reason"] = extract_reason(d2)
        if d2.get("name"):
            out["stepName"] = d2["name"]
    except Exception as e:
        out["reason"] = "获取失败原因出错: %s" % str(e)[:150]
    return out


def fmt_pct(v):
    try:
        return "%.2f%%" % (float(v) * 100)
    except (TypeError, ValueError):
        return "-"


def fmt_time(ms):
    if not ms:
        return "-"
    return datetime.datetime.fromtimestamp(ms / 1000.0, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


# ======================= 输出 =======================
def build_markdown(date_str, project_id, project_name, reports, failed_details):
    lines = []
    ok = [r for r in reports if r.get("status") == "SUCCESS"]
    failed = [r for r in reports if r.get("status") == "FAILED"]
    other = [r for r in reports if r.get("status") not in ("SUCCESS", "FAILED")]
    lines.append("# MeterSphere 测试计划日报 - %s（%s）" % (project_name, date_str))
    lines.append("")
    lines.append("## 总览")
    lines.append("")
    lines.append("- 报告总数：%d ｜ 成功：%d ｜ 失败：%d ｜ 其他：%d" % (len(reports), len(ok), len(failed), len(other)))
    lines.append("- 项目：%s（%s）" % (project_name, project_id))
    lines.append("- 统计口径：createTime 在 %s 00:00 ~ 次日 00:00（东八区）的测试计划报告" % date_str)
    lines.append("")

    if failed_details:
        lines.append("## 失败报告明细")
        lines.append("")
        for i, fd in enumerate(failed_details, 1):
            r = fd["report"]
            db = fd["db"] or {}
            lines.append("### %d. %s" % (i, r.get("name") or "-"))
            lines.append("")
            lines.append("- 测试计划：%s ｜ 创建人：%s ｜ 触发方式：%s ｜ 生成时间：%s" % (
                r.get("testPlanName") or "-", r.get("creator") or "-",
                r.get("triggerMode") or "-", fmt_time(r.get("createTime"))))
            lines.append("- 执行案例数：%s ｜ 成功：%s ｜ 通过率：%s ｜ 执行模式：%s" % (
                db.get("executeCount", "-"), db.get("passCount", "-"),
                fmt_pct(db.get("passRate")), db.get("runMode") or "-"))
            api_fail = db.get("apiFailureCases") or []
            if api_fail and not fd["cases"]:
                lines.append("- 说明：失败为接口用例（%d 个），场景用例失败明细如下为空" % len(api_fail))
            if fd["cases"]:
                lines.append("")
                lines.append("| 失败场景用例 | 编号 | 负责人 | 首个失败步骤 | 失败原因 |")
                lines.append("| --- | --- | --- | --- | --- |")
                for c in fd["cases"]:
                    lines.append("| %s | %s | %s | %s | %s |" % (
                        c["caseName"], c["num"], c["principal"], c["stepName"],
                        c["reason"].replace("|", "\\|").replace("\n", " ")))
            else:
                lines.append("- 未解析到失败场景用例")
            lines.append("")
    else:
        lines.append("## 失败报告明细")
        lines.append("")
        lines.append("当天无失败报告。")
        lines.append("")

    if other:
        lines.append("## 其他状态报告")
        lines.append("")
        lines.append("| 报告名称 | 测试计划 | 创建人 | 状态 |")
        lines.append("| --- | --- | --- | --- |")
        for r in other:
            lines.append("| %s | %s | %s | %s |" % (
                r.get("name") or "-", r.get("testPlanName") or "-", r.get("creator") or "-", r.get("status") or "-"))
        lines.append("")

    lines.append("## 成功报告列表")
    lines.append("")
    if ok:
        lines.append("| 报告名称 | 测试计划 | 创建人 | 生成时间 | 通过率 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for r in sorted(ok, key=lambda x: x.get("createTime") or 0):
            lines.append("| %s | %s | %s | %s | %s |" % (
                r.get("name") or "-", r.get("testPlanName") or "-", r.get("creator") or "-",
                fmt_time(r.get("createTime")), fmt_pct(r.get("passRate"))))
    else:
        lines.append("（无）")
    lines.append("")
    return "\n".join(lines)


def build_dingtalk_text(date_str, project_name, reports, failed_details):
    ok_cnt = sum(1 for r in reports if r.get("status") == "SUCCESS")
    fail_cnt = sum(1 for r in reports if r.get("status") == "FAILED")
    lines = []
    lines.append("### %s-%s-%s" % (date_str, project_name, DINGTALK_KEYWORD))
    lines.append("")
    lines.append("> 测试计划报告总数 **%d** ｜ 成功 **%d** ｜ 失败 **%d**" % (len(reports), ok_cnt, fail_cnt))
    if failed_details:
        lines.append("")
        lines.append("**失败计划：**")
        lines.append("")
        for fd in failed_details:
            r = fd["report"]
            url = fd.get("shareUrl") or ""
            link = " [查看报告](%s)" % url if url else " （无分享链接）"
            lines.append("- %s: %s:%s" % (
                r.get("testPlanName") or r.get("name") or "-", fmt_pct(r.get("passRate")), link))
    return "\n".join(lines)


def send_dingtalk(date_str, project_name, reports, failed_details, webhook):
    if not webhook:
        print("[提示] 未配置 DINGTALK_WEBHOOK，跳过钉钉通知")
        return False
    text = build_dingtalk_text(date_str, project_name, reports, failed_details)
    title = "%s-%s-%s" % (date_str, project_name, DINGTALK_KEYWORD)
    payload = {"msgtype": "markdown", "markdown": {"title": title, "text": text}}
    req = urllib.request.Request(webhook, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        r = json.loads(resp.read().decode("utf-8"))
    if r.get("errcode") != 0:
        raise RuntimeError("钉钉发送失败: %s" % r)
    return True


# ======================= 定时任务自管理（Windows schtasks 封装） =======================
TASK_NAME = "MS_PlanReportDaily"
TASK_BAT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_daily.bat")


def _schtasks(args):
    """运行 schtasks，返回 (returncode, 输出文本)。Windows 输出为 GBK，统一解码。"""
    try:
        p = subprocess.run(["schtasks"] + args, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=TIMEOUT)
    except Exception as e:
        raise RuntimeError("调用 schtasks 失败: %s" % e)
    out = p.stdout.decode("gbk", "replace").strip()
    return p.returncode, out


def _task_exists():
    rc, _ = _schtasks(["/Query", "/TN", TASK_NAME])
    return rc == 0


def _print_next_run():
    rc, out = _schtasks(["/Query", "/TN", TASK_NAME, "/FO", "LIST"])
    if rc == 0:
        for line in out.splitlines():
            if "下次运行时间" in line or "Next Run Time" in line:
                print(line.strip())
                break


def task_schedule(st):
    if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", st):
        print("时间格式应为 HH:MM（24小时制），如 18:00")
        return
    if not os.path.exists(TASK_BAT):
        print("未找到任务壳 %s，无法注册定时任务" % TASK_BAT)
        return
    # 一律重建任务（/F 覆盖）：schtasks /Change 会触发密码输入提示，
    # 且 /RU "" 会把任务从"仅登录时运行"悄悄改成交互/后台模式（空密码可能被安全策略拒绝运行）
    existed = _task_exists()
    now = datetime.datetime.now()
    hh, mm = st.split(":")
    start_date = now.strftime("%Y/%m/%d")
    if (int(hh), int(mm)) <= (now.hour, now.minute):
        # 设定时间今天已过：锚定到明天，否则任务调度器会立即补跑一次（误发通知）并漂移每日计划时间
        start_date = (now + datetime.timedelta(days=1)).strftime("%Y/%m/%d")
    rc, out = _schtasks(["/Create", "/TN", TASK_NAME, "/TR", TASK_BAT,
                         "/SC", "DAILY", "/ST", st, "/SD", start_date, "/F"])
    print("%s定时任务: %s" % ("更新" if existed else "创建", out))
    if rc == 0:
        _print_next_run()


def task_show():
    if not _task_exists():
        print("定时任务 %s 不存在" % TASK_NAME)
        return
    rc, out = _schtasks(["/Query", "/TN", TASK_NAME, "/FO", "LIST", "/V"])
    print(out)


def task_remove():
    if not _task_exists():
        print("定时任务 %s 不存在，无需删除" % TASK_NAME)
        return
    rc, out = _schtasks(["/Delete", "/TN", TASK_NAME, "/F"])
    print("删除定时任务: %s" % out)


# ======================= 主流程 =======================
def main():
    global DINGTALK_KEYWORD, BASE_URL
    parser = argparse.ArgumentParser(description="MeterSphere 测试计划日报统计")
    parser.add_argument("--date", default=datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d"),
                        help="统计日期 YYYY-MM-DD，默认当天")
    parser.add_argument("--project-id", default=PROJECT_ID, help="MS 项目ID")
    parser.add_argument("--out", default="", help="MD 输出路径，默认当前目录 ms_plan_report_{date}.md")
    parser.add_argument("--webhook", default=DINGTALK_WEBHOOK, help="钉钉机器人 webhook，留空跳过通知")
    parser.add_argument("--keyword", default=DINGTALK_KEYWORD, help="钉钉机器人安全关键词，需同时出现在标题和正文")
    parser.add_argument("--base-url", default=BASE_URL, help="MeterSphere 地址，默认 " + BASE_URL)
    parser.add_argument("--no-dingtalk", action="store_true", help="禁用钉钉通知")
    parser.add_argument("--schedule", metavar="HH:MM", default="",
                        help="创建或更新每日定时任务（任务不存在则创建，存在则只改时间）")
    parser.add_argument("--show-task", action="store_true", help="查看定时任务状态")
    parser.add_argument("--remove-task", action="store_true", help="删除定时任务")
    args = parser.parse_args()

    if args.schedule:
        task_schedule(args.schedule)
        return
    if args.show_task:
        task_show()
        return
    if args.remove_task:
        task_remove()
        return

    DINGTALK_KEYWORD = args.keyword
    BASE_URL = args.base_url

    _aes_self_check()

    print("== MeterSphere 测试计划日报 %s ==" % args.date)
    project_name = get_project_name(args.project_id)
    reports = list_day_reports(args.date, args.project_id)
    ok_cnt = sum(1 for r in reports if r.get("status") == "SUCCESS")
    fail_cnt = sum(1 for r in reports if r.get("status") == "FAILED")
    print("项目: %s | 报告总数: %d | 成功: %d | 失败: %d | 其他: %d" % (
        project_name, len(reports), ok_cnt, fail_cnt, len(reports) - ok_cnt - fail_cnt))

    failed_details = []
    for r in reports:
        if r.get("status") != "FAILED":
            continue
        print("  下钻失败报告: %s" % r.get("name"))
        db = None
        cases = []
        try:
            db = get_report_db(r["id"])
            for sc in (db or {}).get("scenarioFailureCases") or []:
                cases.append(drill_failed_case(sc))
        except Exception as e:
            print("    获取报告详情失败: %s" % e)
        failed_details.append({"report": r, "db": db, "cases": cases})

    md = build_markdown(args.date, args.project_id, project_name, reports, failed_details)
    out_path = args.out or os.path.join(os.getcwd(), "ms_plan_report_%s.md" % args.date)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(md)
    print("MD 报告已生成: %s" % out_path)

    if args.no_dingtalk:
        return
    if fail_cnt == 0:
        print("当天无失败报告，不发送钉钉通知")
        return
    for fd in failed_details:
        fd["shareUrl"] = generate_share_url(fd["report"]["id"])
    try:
        if send_dingtalk(args.date, project_name, reports, failed_details, args.webhook):
            print("钉钉通知已发送")
    except Exception as e:
        print("钉钉通知失败: %s" % e)


if __name__ == "__main__":
    main()
