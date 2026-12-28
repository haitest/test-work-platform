# -*- coding: utf-8 -*-
"""查询编排：鉴权校验 -> 账户/用户属性解析 -> 并发拉取配置 -> 归一化分组聚合。

对外暴露 query(payload, config_override)、rule_detail(payload, ...) 与 login(...) 便捷转发。
设计原则：任一子项失败都隔离为该卡片错误，不影响其余分类返回。
"""
import re
import json
import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import config as C
from . import client
from . import endpoints as R
from . import auth as A
from . import display

_LIST_KEYS = ["list", "rows", "records", "data", "Data", "items", "result",
              "content", "dataList", "List", "array", "body", "Body"]
_CELL_CAP = 400
_RAW_CAP = 3000
_GENERIC_OK = {"", "success", "ok", "查询成功", "查询成功！", "获取分页列表",
               "操作成功", "成功", "获取成功"}

# ---------------- 加油包联动（单均标准只展示被本月活动引用的） ----------------
_FUEL_STD_KEY = "priorityAddFee"            # 加油包单均标准
_FUEL_ACT_KEY = "priorityAddFeeActivity"    # 接单加油包活动
# 活动列表(queryPageList)不返回人群→标准关联，须逐个查活动详情(queryModel)取 ruleList[].addFeeRule
_FUEL_ACT_DETAIL_PATH = "/api/v1/orderPrice/priorityAddFeeActivity/queryModel"
# 需保留原始行(含未美化 id)以做关联过滤的端点
_LINKAGE_RAW_KEYS = {_FUEL_STD_KEY, _FUEL_ACT_KEY}


def login(domain, login_name, password, config_override=None):
    return A.login(domain, login_name, password, C.get_settings(config_override))


# ---------------- 参数渲染 ----------------
_PH = re.compile(r"\{(\w+)\}")


def render_params(params, ctx):
    """把 params 里的 {占位符} 用 ctx 替换；整串占位符保留原始类型（int 等）。"""
    def sub(v):
        if isinstance(v, str):
            m = _PH.fullmatch(v)
            if m:
                return ctx.get(m.group(1), "")
            return _PH.sub(lambda mm: str(ctx.get(mm.group(1), "")), v)
        if isinstance(v, list):
            return [sub(x) for x in v]
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        return v
    return {k: sub(v) for k, v in (params or {}).items()}


# ---------------- 结果归一化 ----------------
def _cell(v):
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False)
        return s if len(s) <= _CELL_CAP else s[:_CELL_CAP] + "…"
    if isinstance(v, str) and len(v) > _CELL_CAP:
        return v[:_CELL_CAP] + "…"
    return v


def _find_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in _LIST_KEYS:
            if isinstance(data.get(k), list):
                return data[k]
        for v in data.values():          # 再下探一层
            if isinstance(v, dict):
                for k in _LIST_KEYS:
                    if isinstance(v.get(k), list):
                        return v[k]
    return None


def extract_table(data, settings, key=None):
    """尝试把 data 规整成 (rows, columns)。非列表结构返回 (None, None)。
    key 用于在列数上限截断前先按展示规格剔除隐藏列、把重点列提前。"""
    arr = _find_list(data)
    if arr is None:
        return None, None
    rows = [r for r in arr if isinstance(r, dict)]
    if not rows:
        return None, None
    rows = rows[: settings["max_rows"]]
    cols = []
    for r in rows:
        for k in r.keys():
            if k not in cols:
                cols.append(k)
    if key:
        cols = display.prepare_columns(key, cols)
    cols = cols[: settings["max_cols"]]
    simple = [{c: _cell(r.get(c)) for c in cols} for r in rows]
    return simple, cols


def _truncate_raw(data):
    # 标量 0 / 空串 / 空容器 一律视为“无数据”，前端据此显示“无配置”
    if data is None or data == 0 or data == "" or data == [] or data == {}:
        return None
    try:
        s = json.dumps(data, ensure_ascii=False)
    except Exception:
        s = str(data)
    return s if len(s) <= _RAW_CAP else s[:_RAW_CAP] + "…"


def _deep_find(obj, keys, depth=0):
    if depth > 4:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] not in (None, ""):
                return obj[k]
        for v in obj.values():
            r = _deep_find(v, keys, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for it in obj[:5]:
            r = _deep_find(it, keys, depth + 1)
            if r is not None:
                return r
    return None


def _pick(data, keys):
    if isinstance(data, dict):
        for k in keys:
            if k in data and data[k] not in (None, ""):
                return data[k]
    return _deep_find(data, keys)


# ---------------- 账户/用户属性解析 ----------------
def resolve_account(user_type, ctx, tokens, settings):
    account = {}
    raw = {}
    errors = []
    for st in R.RESOLUTION.get(user_type, []):
        dom = st["domain"]
        base = settings["domains"][dom]["base"]
        params = render_params(st["params"], ctx)
        optional = st.get("optional")
        if (st.get("method") or "POST").upper() == "GET":
            res = client.get(base, st["path"], tokens.get(dom), params, settings["read_timeout"])
        else:
            res = client.post(base, st["path"], tokens.get(dom), st["ctype"], params, settings["read_timeout"])
        if res["transport_error"]:
            if not optional:
                errors.append("%s：%s" % (st["name"], res["transport_error"]))
            continue
        ok, data, msg = client.unpack(res["json"])
        if not ok and not optional:
            errors.append("%s：%s" % (st["name"], msg or "业务失败"))
        if isinstance(data, dict):
            raw[st["key"]] = data
            for label, keys in st["pick"].items():
                if account.get(label) not in (None, ""):
                    continue
                val = _pick(data, keys)
                if val not in (None, ""):
                    account[label] = val
    if account.get("等级ID(GradeId)") not in (None, ""):
        ctx["gradeId"] = account["等级ID(GradeId)"]
    if account.get("等级值") not in (None, ""):
        ctx["grade"] = account["等级值"]
    if account.get("手机号") not in (None, ""):
        ctx["mobile"] = account["手机号"]
    return account, raw, errors


# ---------------- 优惠券参数 ----------------
def build_coupon(kind, ctx, settings):
    p = dict(R.COUPON_PARAMS[kind])
    p["PageSize"] = str(settings["page_size"])
    # 优惠券查询固定用 UserID（实测可用）；即便手机号已是明文也不作查询键，避免“未找到用户详细信息”
    p["Mobile"] = ""
    p["UserID"] = str(ctx.get("userIdStr") or "")
    return p


# ---------------- 单端点调用 ----------------
def _section(e, order, ok, message="", rows=None, columns=None, raw=None, count=None):
    if isinstance(message, str) and len(message) > 400:
        message = message[:400] + "…"
    det = e.get("detail") or {}
    return {
        "key": e["key"], "name": e["name"], "category": e["category"],
        "domain": e["domain"], "path": e["path"], "order": order,
        "ok": bool(ok), "message": message or "", "note": e.get("note", ""),
        "count": count, "columns": columns or [], "rows": rows or [], "raw": raw,
        "detailIdField": display.label_for(e["key"], det.get("idField", "")) if det.get("idField") else "",
    }


def _call_one(e, order, ctx, tokens, settings):
    dom = e["domain"]
    base = settings["domains"][dom]["base"]
    token = tokens.get(dom)
    if e.get("dynamic") in ("coupon", "coupon_ka"):
        params = build_coupon(e["dynamic"], ctx, settings)
    else:
        params = render_params(e.get("params"), ctx)
    res = client.post(base, e["path"], token, e["ctype"], params, settings["read_timeout"])
    if res["transport_error"]:
        return _section(e, order, False, message=res["transport_error"])
    if res["json"] is None:
        return _section(e, order, False,
                        message="非 JSON 响应 (HTTP %s): %s" % (res["http_status"], (res["text"] or "")[:150]),
                        raw=_truncate_raw(res["text"]))
    ok, data, msg = client.unpack(res["json"])
    if ok and isinstance(msg, str) and msg.strip() in _GENERIC_OK:
        msg = ""
    # 计价政策：城市(Data=政策项数组)/大客(Data.policyDataList[*].policyAttrList) -> 4 列紧凑表
    if e["key"] in display.POLICY_KEYS:
        pitems = display.extract_policy_items(data)
        if pitems:
            pcols, prows = display.beautify_policy(pitems)
            if pcols is not None:
                # count 用政策项总数（非并排后的行数），徽章显示"N 条"= N 项政策
                return _section(e, order, ok, message=msg, rows=prows, columns=pcols, count=len(pitems))
    rows, cols = extract_table(data, settings, e["key"])
    if rows is not None:
        cols, rows = display.beautify_list(e["key"], cols, rows)
        sec = _section(e, order, ok, message=msg, rows=rows, columns=cols, count=len(rows))
        if e["key"] in _LINKAGE_RAW_KEYS:
            # 保留与美化后 rows 同序的原始行（含未改名字段 id），供加油包关联过滤按索引对齐
            arr = _find_list(data) or []
            sec["_rawList"] = [r for r in arr if isinstance(r, dict)][: settings["max_rows"]]
        return sec
    if _find_list(data) is not None:
        # 列表型包装但为空（如 {List:[], Count:0}）-> 无配置
        return _section(e, order, ok, message=msg, count=0)
    return _section(e, order, ok, message=msg, raw=_truncate_raw(data),
                    count=(len(data) if isinstance(data, list) else None))


# ---------------- 加油包联动：单均标准 ← 活动引用 ----------------
def _fuel_used_rule_ids(act_raw, base, token, settings):
    """逐个加油包活动查详情(queryModel)，收集 ruleList[].addFeeRule（被引用的单均标准 id 集合）。"""
    ids = [a.get("id") for a in act_raw if isinstance(a, dict) and a.get("id") not in (None, "")]
    used = set()
    if not ids:
        return used

    def _one(aid):
        out = set()
        res = client.post(base, _FUEL_ACT_DETAIL_PATH, token, "json", {"id": aid}, settings["read_timeout"])
        if res["json"] is None:
            return out
        ok, data, _ = client.unpack(res["json"])
        if ok and isinstance(data, dict):
            for r in (data.get("ruleList") or []):
                v = r.get("addFeeRule") if isinstance(r, dict) else None
                if v not in (None, ""):
                    try:
                        out.add(int(v))
                    except Exception:
                        out.add(v)
        return out

    with ThreadPoolExecutor(max_workers=min(settings["concurrency"], len(ids))) as ex:
        for s in ex.map(_one, ids):
            used |= s
    return used


def _apply_fuel_linkage(sections, tokens, settings):
    """加油包单均标准(priorityAddFee) 只保留被本月加油包活动(priorityAddFeeActivity)引用的：
      - 活动查询失败：无法判定，保留标准原样；
      - 无活动：从结果移除标准卡片（"没有加油包活动则不展示"）；
      - 有活动：逐个查活动详情取 ruleList[].addFeeRule，按 id 过滤标准行
        （原始行与美化行同序，按索引对齐）。就地修改 sections。"""
    std = next((s for s in sections if s.get("key") == _FUEL_STD_KEY), None)
    act = next((s for s in sections if s.get("key") == _FUEL_ACT_KEY), None)
    if std is None or act is None or not act.get("ok"):
        return
    act_raw = act.get("_rawList") or []
    if not act_raw:
        if std in sections:
            sections.remove(std)
        return
    dom = act.get("domain", "city")
    base = settings["domains"][dom]["base"]
    used = _fuel_used_rule_ids(act_raw, base, tokens.get(dom), settings)
    std_raw = std.get("_rawList") or []
    std_rows = std.get("rows") or []
    if not std_raw or not std_rows:
        return

    def _sid(r):
        v = r.get("id") if isinstance(r, dict) else None
        try:
            return int(v)
        except Exception:
            return v

    keep = [i for i, r in enumerate(std_raw) if i < len(std_rows) and _sid(r) in used]
    std["rows"] = [std_rows[i] for i in keep]
    std["count"] = len(keep)
    std["note"] = ("仅展示被本月加油包活动引用的单均标准（活动→人群→单均标准 addFeeRule）；"
                   "本月 %d 个活动共引用 %d 个标准" % (len(act_raw), len(used)))


# ---------------- 主入口 ----------------
def query(payload, config_override=None):
    t0 = datetime.datetime.now()
    settings = C.get_settings(config_override)
    user_type = (payload.get("userType") or "user").strip()
    user_id = str(payload.get("userId") or "").strip()
    city_id = str(payload.get("cityId") or "").strip()
    tokens = payload.get("tokens") or {}

    if user_type not in C.USER_TYPES:
        return {"ok": False, "error": "未知用户类型: %s" % user_type}
    if not user_id or not city_id:
        return {"ok": False, "error": "请输入 userId 和 cityId"}

    need_domains = C.USER_TYPES[user_type]["domains"]
    missing = [d for d in need_domains if not (tokens.get(d) or "").strip()]
    if missing:
        labels = "、".join(C.DOMAINS[d]["label"] for d in missing)
        return {"ok": False, "error": "缺少 %s 的登录 token，请先在上方登录或粘贴 token" % labels}

    def _num(s):
        try:
            return int(s)
        except Exception:
            return s

    now = datetime.datetime.now()
    ctx = {
        "cityId": _num(city_id), "userId": _num(user_id), "userIdStr": user_id,
        "gradeId": "", "grade": "", "mobile": "", "pageSize": settings["page_size"],
        "yyyyMM": now.strftime("%Y%m"), "yyyy_MM": now.strftime("%Y-%m"),
        "dynUserType": C.USER_TYPES[user_type]["dyn_usertype"],
        "priceUserType": C.USER_TYPES[user_type]["price_usertype"],
        "sendType": str(payload.get("sendType") or "0"),
    }

    account, account_raw, account_errors = resolve_account(user_type, ctx, tokens, settings)

    order_map = {e["key"]: i for i, e in enumerate(R.ENDPOINTS)}
    tasks, sections = [], []
    for e in R.ENDPOINTS:
        if user_type not in e["usertypes"]:
            continue
        order = order_map.get(e["key"], 999)
        if not (tokens.get(e["domain"]) or "").strip():
            sections.append(_section(e, order, False, message="缺少 %s token" % C.DOMAINS[e["domain"]]["label"]))
            continue
        miss_req = [rq for rq in e.get("requires", []) if ctx.get(rq) in (None, "")]
        if miss_req:
            sections.append(_section(e, order, False,
                                     message="依赖字段 %s 未解析到（账户解析可能失败），已跳过" % "/".join(miss_req)))
            continue
        tasks.append((e, order))

    if tasks:
        with ThreadPoolExecutor(max_workers=settings["concurrency"]) as ex:
            futs = [ex.submit(_call_one, e, o, ctx, tokens, settings) for e, o in tasks]
            for f in as_completed(futs):
                try:
                    sections.append(f.result())
                except Exception as ex2:
                    sections.append({"key": "?", "name": "异常", "category": "其他", "domain": "",
                                     "path": "", "order": 999, "ok": False, "message": str(ex2),
                                     "note": "", "count": None, "columns": [], "rows": [], "raw": None})

    # 加油包联动：单均标准只保留被本月活动引用的；无活动则移除标准卡片
    _apply_fuel_linkage(sections, tokens, settings)
    # 关联用的原始行仅供后端过滤，不下发前端
    for s in sections:
        s.pop("_rawList", None)

    cat_index = {c: i for i, c in enumerate(R.CATEGORY_ORDER)}
    sections.sort(key=lambda s: (cat_index.get(s["category"], 99), s["order"]))

    ok_count = sum(1 for s in sections if s["ok"])
    elapsed = int((datetime.datetime.now() - t0).total_seconds() * 1000)
    return {
        "ok": True, "userType": user_type, "userTypeLabel": C.USER_TYPES[user_type]["label"],
        "userId": user_id, "cityId": city_id,
        "account": account, "accountRaw": _truncate_raw(account_raw), "accountErrors": account_errors,
        "sections": sections,
        "priceRuleCtx": {"gradeId": ctx.get("gradeId", ""), "grade": ctx.get("grade", ""),
                         "priceUserType": ctx.get("priceUserType", 0), "sendType": ctx.get("sendType", "0")},
        "summary": {"total": len(sections), "ok": ok_count, "fail": len(sections) - ok_count},
        "elapsedMs": elapsed,
        "queriedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------- 记录详情钻取（目前用于计价规则） ----------------
def rule_detail(payload, config_override=None):
    """按记录 ID 查询某配置项的详情；端点需声明 detail={path,ctype,idField,params}。"""
    settings = C.get_settings(config_override)
    key = (payload.get("key") or "").strip()
    rid = payload.get("id")
    tokens = payload.get("tokens") or {}
    e = next((x for x in R.ENDPOINTS if x["key"] == key), None)
    if not e or not e.get("detail"):
        return {"ok": False, "error": "该配置项不支持详情查询"}
    if rid in (None, ""):
        return {"ok": False, "error": "缺少记录 ID"}
    dom = e["domain"]
    token = (tokens.get(dom) or "").strip()
    if not token:
        return {"ok": False, "error": "缺少 %s 的登录 token，请先登录" % C.DOMAINS[dom]["label"]}
    d = e["detail"]
    params = render_params(d.get("params"), {"id": rid})
    base = settings["domains"][dom]["base"]
    res = client.post(base, d["path"], token, d.get("ctype", "form"), params, settings["read_timeout"])
    if res["transport_error"]:
        return {"ok": False, "error": res["transport_error"]}
    if res["json"] is None:
        return {"ok": False, "error": "非 JSON 响应 (HTTP %s)" % res["http_status"],
                "raw": _truncate_raw(res["text"])}
    ok, data, msg = client.unpack(res["json"])
    if ok and isinstance(msg, str) and msg.strip() in _GENERIC_OK:
        msg = ""
    rows, cols = None, None
    if isinstance(data, dict) and data:
        # 详情为单个对象 -> 美化并转「字段/值」两列表（中文字段名 + 计价规则解码）
        cols, rows = display.beautify_detail(e["key"], data)
        if cols is None:
            rows = [{"字段": k, "值": _cell(v)} for k, v in data.items()]
            cols = ["字段", "值"]
    else:
        rows, cols = extract_table(data, settings, e["key"])
        if rows is not None:
            cols, rows = display.beautify_list(e["key"], cols, rows)
    return {"ok": bool(ok), "message": msg or "", "name": e.get("name", ""), "id": rid,
            "columns": cols or [], "rows": rows or [],
            "raw": None if rows else _truncate_raw(data)}


# ---------------- 列表按 sendType 局部刷新（卡片内切换订单类型） ----------------
def rule_list(payload, config_override=None):
    """按 sendType 单独刷新某个列表端点（当前用于「计价规则」卡片内切换订单类型），
    不重跑其它端点。入参：userType(工具级 user/merchant/ka)、cityId、gradeId、grade、
    sendType、tokens。返回与 _section 同构的字典，前端可直接 renderSection 重绘该卡片。"""
    settings = C.get_settings(config_override)
    key = (payload.get("key") or "userOrderPriceRule").strip()
    e = next((x for x in R.ENDPOINTS if x["key"] == key), None)
    if not e:
        return {"ok": False, "error": "未知配置项: %s" % key}

    def _err(msg):
        return {"ok": False, "key": key, "name": e.get("name", ""), "category": e.get("category", ""),
                "domain": e.get("domain", ""), "path": e.get("path", ""), "order": 0, "message": msg,
                "note": "", "count": None, "columns": [], "rows": [], "raw": None,
                "detailIdField": "", "sendType": str(payload.get("sendType", "0"))}

    tokens = payload.get("tokens") or {}
    dom = e["domain"]
    if not (tokens.get(dom) or "").strip():
        return _err("缺少 %s 的登录 token，请先登录" % C.DOMAINS[dom]["label"])
    grade_id = payload.get("gradeId")
    if grade_id in (None, ""):
        return _err("缺少等级ID(GradeId)，请先执行一次完整查询以解析账户等级")

    def _n(s):
        try:
            return int(s)
        except Exception:
            return s

    user_type = (payload.get("userType") or "user").strip()
    grade = payload.get("grade")
    ctx = {
        "cityId": _n(payload.get("cityId")), "gradeId": grade_id,
        "grade": grade if grade is not None else "",
        "sendType": str(payload.get("sendType", "0")),
        "priceUserType": C.USER_TYPES.get(user_type, {}).get("price_usertype", 0),
        "pageSize": settings["page_size"],
    }
    section = _call_one(e, 0, ctx, tokens, settings)
    section["sendType"] = ctx["sendType"]
    return section
