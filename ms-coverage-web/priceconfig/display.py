# -*- coding: utf-8 -*-
"""展示美化层：把接口返回的原始字段名 / 编码值，转成后台页面那样的中文、可读形式。

规则忠实移植自前端 Vue 组件：
  - 列表展示列与列名：PtMiddleGroundAdmin views/ratingManage/ratingList/index.vue
  - 计价规则详情解码：NewCityAdmin components/UUDialog/BasePriceRule/index.vue

分两层：
  1) 全局通用（LABELS 中文名 / 枚举 XxxText 优先 / 金额 / 时间 / 布尔）——对所有端点生效；
  2) 按 key 的 SPECS（列白名单 + 顺序、专属标签、金额列）与 DETAIL_ORDER（详情字段顺序）。

对外：beautify_list(key, columns, rows) -> (columns, rows)
      beautify_detail(key, data_dict)  -> (columns, rows)   # 详情转「字段/值」两列
      label_for(key, field)            -> 中文名（供 detailIdField 映射）
任何异常都回退原始数据，绝不影响查询主流程。
"""
import json
import datetime

# ---------------- 全局字段中文名 ----------------
LABELS = {
    # 通用
    "ID": "记录ID", "Id": "记录ID", "id": "记录ID",
    "CityID": "城市ID", "CityId": "城市ID", "cityId": "城市ID", "CityName": "城市",
    "UserType": "用户类型", "UserTypeText": "用户类型",
    "Grade": "等级值", "GradeText": "用户等级", "GradeName": "等级名称",
    "GradeID": "等级ID", "GradeId": "等级ID", "gradeId": "等级ID",
    "ServiceType": "服务类型", "ServiceTypeText": "服务类型",
    "SendType": "订单类型", "SendTypeText": "订单类型",
    "StratFee": "起步价", "StartFee": "起步价",
    "IndustryName": "行业", "IndustryId": "行业ID",
    "AddTime": "添加时间", "UpdateTime": "更新时间", "CreateTime": "创建时间",
    "State": "状态", "StateText": "状态", "Status": "状态", "StatusText": "状态",
    "Commission": "等级抽佣", "DeliveryLevel": "履约层级",
    "SecondaryAgentName": "二级代理商", "Note": "说明",
    "DeliveryTimeType": "计价时效类型",
    # 计价规则详情（BasePriceRule）
    "DriverPriceMultiple": "加价金额倍数",
    "DriverNightAddFeeMultiple": "夜间加价金额倍数",
    "DriverAppendWeightMoneyMultiple": "追加续重费金额倍数",
    "DriverAppendWaitMoneyMultiple": "追加等待费金额倍数",
    "DriverAppendDistanceMoneyMultiple": "追加距离误差费金额倍数",
    "StartFeePriceRule": "起步价规则",
    "UserPriceRule": "用户：基础计价规则",
    "DriverPriceRule": "跑男价格规则",
    "UserOverstepRule": "用户超出后的价格规则",
    "DriverOverstepRule": "跑男超出后的价格规则",
    "MerchantMultPriceRule": "商户追加子单计价方式",
    "MerchantMultPriceOverstepRule": "商户追加子单超出规则",
    "DriverMultPriceRule": "追加子单跑男计价方式",
    "DriverMultPriceOverstepRule": "追加子单跑男超出规则",
    "UserWayPointServiceFee": "用户途经点服务费",
    "DriverWayPointServiceFee": "跑男途经点服务费",
    "UserDistancePriceWayText": "用户计价方式",
    "DriverDistancePriceWayText": "跑男计价方式",
    "SpecialNightAddFeeMultiple": "特惠·夜间加价下浮%",
    "SpecialAddFeeMultiple": "特惠·加价下浮%",
    "SpecialUserPriceRuleRatio": "特惠·用户下浮比例",
    "SpecialDriverPriceRuleRatio": "特惠·跑男下浮比例",
    "SpecialUserPriceOverstepRuleRatio": "特惠·用户超出下浮比例",
    "SpecialDriverPriceOverstepRuleRatio": "特惠·跑男超出下浮比例",
    "QueueTimeUnitInterval": "排队计时单位间隔",
    # ---- 通用驼峰/小写变体（多端点共用）----
    "cityName": "城市", "createTime": "创建时间", "createTimeStr": "创建时间",
    "updateTime": "更新时间", "updateTimeStr": "更新时间", "addTime": "添加时间",
    "lastUpdateTime": "最后更新时间", "operater": "操作人", "operator": "操作人",
    "operatorName": "操作人", "operatorId": "操作人ID", "creator": "创建人",
    "creatorUserid": "创建人ID", "status": "状态", "state": "状态",
    "stateName": "状态", "statusName": "状态", "ruleName": "规则名称", "name": "名称",
    "month": "月份", "money": "金额", "sort": "排序", "Sort": "排序", "reason": "原因",
    "userId": "用户ID", "userIds": "用户ID", "appIds": "应用ID", "userType": "用户类型",
    "userTypeText": "用户类型", "userGradeText": "用户等级", "sendType": "订单类型",
    "gradeName": "等级名称", "secondaryAgentId": "二级代理ID", "secondaryAgentName": "二级代理",
    # ---- 夜间加价 nightAddFee ----
    "DeliveryTimeTypeText": "计价时效类型", "EndTime": "结束时间", "EndTimeStr": "结束时间",
    "StartTime": "开始时间", "StartTimeStr": "开始时间", "FencingID": "围栏ID",
    "GoodsType": "物品类型", "MerchantFareMoney": "商户跑腿费加价", "MerchantMoneyType": "商户金额类型",
    # ---- 物品重量加价 goodsWeightAddFee ----
    "AddPriceNote": "加价说明", "GoodsCategoryText": "物品品类", "GoodsCategory": "物品品类",
    "MaxNum": "重量上限", "MinNum": "重量下限", "Money": "金额", "Name": "名称",
    "PositionText": "计价位置", "Position": "计价位置",
    # ---- 范围加价 fareRuleAddFee ----
    "AddPriceTitle": "加价名称", "DayStime": "每日开始时间", "DayEtime": "每日结束时间",
    "Stime": "开始时间", "Etime": "结束时间", "Distance": "距离", "ExecutionInterval": "执行间隔",
    "ExecutionTimeText": "执行时段", "ExecutionTypeText": "执行类型", "FareMoney": "加价金额",
    "FareType": "加价方式",
    # ---- 范围加价限制 rangeAddFeeLimit ----
    "deliveryTimeType": "计价时效类型", "deliveryTimeTypeName": "计价时效类型",
    "MoneyType": "加价类型", "moneyType": "加价类型",
    "dynamicCrowdIds": "动态人群ID", "dynamicCrowdNames": "动态人群",
    "finishOrderInterval": "完成单区间", "finishOrderMax": "完成单上界", "finishOrderMin": "完成单下界",
    "hangingInterval": "挂单量区间", "hangingMax": "挂单量上界", "hangingMin": "挂单量下界",
    "maxAmount": "最大金额", "maxMultiple": "最大倍数",
    # ---- 交通工具加价 transportAddFee ----
    "addFeeRule": "加价规则", "addFeeText": "加价显示文本", "addFeeValue": "加价数值",
    "driverIcon": "跑男端图标", "driverNote": "跑男端说明", "markingIcon": "标记图标",
    "showStateText": "展示状态", "transportDesc": "交通工具描述", "transportName": "交通工具名称",
    "transportSpec": "交通工具规格",
    # ---- 加油包单均标准 priorityAddFee ----
    "addfeeMoney": "加价金额(分)", "addfeeType": "加价方式", "addfeeRule": "加价规则",
    "distancePriceType": "距离计价方式", "ruleList": "计价明细",
    # ---- 加油包活动 priorityAddFeeActivity ----
    "activityName": "活动名称", "activityMonth": "活动月份", "amountUseCreate": "下单使用额度(分)",
    "amountUseFinish": "完单使用额度(分)", "startDay": "开始日期", "endDay": "结束日期",
    "dayStartTime": "每日起始时间", "dayEndTime": "每日结束时间", "applyStatus": "审批状态",
    "addApprovalRejected": "新增审批被拒", "approvalId": "审批实例ID",
    # ---- 限时补贴 timeSubsidy* ----
    "createOrderSubsidy": "下单补贴", "createOrderSubsidyRate": "下单补贴比例",
    "finishOrderSubsidy": "完单补贴", "subsidyRule": "补贴规则", "subsidyRuleType": "补贴规则类型",
    "rows": "档位明细",
    # ---- 商户折扣限制 merchantDiscountLimit ----
    "distanceConfig": "距离配置", "timeConfig": "时段配置",
    # ---- 渠道计价规则 channelPriceRuleConfig ----
    "billingUnitM": "计价单位(米)", "discountCap": "折扣封顶(元)", "discountExpr": "折扣表达式",
    "discountFlatRate": "全程实付比例", "discountOverRate": "超出折扣实付比例", "discountSegments": "折扣分段",
    "expressType": "时效类型", "followChannel": "跟随渠道", "nightSurchargeExpr": "夜间加价表达式",
    "overUnitPrice": "超距单价(元)", "platformCode": "平台编码", "ruleExpr": "分段计价规则",
    # ---- 多渠道竞价 multiChannelBidding ----
    "compareRank": "比价对照名次", "maxDistance": "比价跟随距离上限(米)", "marginFloor": "毛利率下限",
    "incomeFloors": "跑男最低收入分段",
    # ---- 开放平台限流 openApiOrderLimit ----
    "distanceRules": "距离规则", "ruleType": "规则类型",
}

# ---------------- 全局隐藏（内部 / 冗余字段） ----------------
# FareType 无业务意义（加价类型以 MoneyType 为准），全局不展示
HIDDEN = {"isOldUrgent", "FareType", "FareTypeText"}

# ---------------- 全局枚举（编码 -> 中文，对所有端点生效） ----------------
ENUMS = {
    # 计价时效类型：-1全部 / 0标准配送 / 1加急专送
    "DeliveryTimeType": {"-1": "全部", "0": "标准配送", "1": "加急专送"},
    "deliveryTimeType": {"-1": "全部", "0": "标准配送", "1": "加急专送"},
    # 加价类型（范围加价 rangeAddFeeLimit/queryList 返回）：1固定金额 / 2倍数加价
    "MoneyType": {"1": "固定金额", "2": "倍数加价"},
    "moneyType": {"1": "固定金额", "2": "倍数加价"},
}

# ---------------- 金额字段（值为数字时加 ¥） ----------------
MONEY = {"StratFee", "StartFee"}

# ---------------- 计价规则编码字段 ----------------
LADDER = {"UserPriceRule", "DriverPriceRule"}            # "距离|价格,距离|价格"（单位随 SendType）
MULT = {"MerchantMultPriceRule", "DriverMultPriceRule"}  # "距离|价格"（固定公里）
STARTFEE = {"StartFeePriceRule"}                         # "距离|价格"（单段）
OVERSTEP = {"UserOverstepRule", "DriverOverstepRule"}    # "每X|加价Y"
OVERSTEP_KM = {"MerchantMultPriceOverstepRule", "DriverMultPriceOverstepRule"}
RATIO_SRC = {"UserPriceRule": "SpecialUserPriceRuleRatio",
             "DriverPriceRule": "SpecialDriverPriceRuleRatio"}
_CODED = LADDER | MULT | STARTFEE | OVERSTEP | OVERSTEP_KM

# ---------------- 每个 key 的列表展示规格 ----------------
SPECS = {
    "userOrderPriceRule": {
        "columns": ["ID", "CityName", "UserTypeText", "GradeText", "ServiceTypeText",
                    "SendTypeText", "StratFee", "IndustryName", "UpdateTime"],
        "labels": {"ID": "记录ID"},
        "money": ["StratFee"],
    },
    # 加油包单均标准 / 单均补贴标准：ruleName 语义是「标准名称」而非通用「规则名称」
    "priorityAddFee": {"labels": {"ruleName": "标准名称"}},
    "timeSubsidyRule": {"labels": {"ruleName": "标准名称"}},
    # 范围加价：白名单制，只展示以下 12 列（顺序即展示顺序），其余字段一律不展示；
    # 加价金额取 MoneyTypeText，计价时效类型全局枚举转中文
    "fareRuleAddFee": {
        "columns": ["Name", "AddPriceTitle", "MoneyTypeText", "AddTime", "CityName",
                    "DeliveryTimeType", "ExecutionTimeText", "ExecutionTypeText",
                    "FencingName", "GoodsType", "GradeName", "LimitMaxAddFee"],
        "labels": {
            "MoneyTypeText": "加价金额",
            "FencingName": "加价范围",
            "LimitMaxAddFee": "加价上限",
        },
    },
    # 范围加价限制：加价类型以 MoneyType 编码为准(1固定金额/2倍数加价)，屏蔽陈旧文本字段
    "rangeAddFeeLimit": {
        "hide": ["MoneyTypeText", "moneyTypeText"],
        "force": ["MoneyType", "moneyType"],
    },
    # 交通工具加价：白名单制，只展示以下 7 列（顺序即展示顺序）；
    # 白名单支持候选组(取第一个命中)，兼容字段大小写拼写差异
    "transportAddFee": {
        "columns": [
            ["ID", "Id", "id"],
            ["CityName", "cityName"],
            "transportName",
            "transportSpec",
            "addFeeText",
            "transportType",
            ["showStateText", "showState"],
        ],
        "labels": {
            "transportType": "交通工具类型编号",
            "showState": "展示状态",
        },
    },
}

# ---------------- 详情字段优先顺序（未列出的字段自动追加在后） ----------------
DETAIL_ORDER = {
    "userOrderPriceRule": [
        "GradeText", "UserTypeText", "SendTypeText", "DeliveryTimeType",
        "DriverPriceMultiple", "DriverNightAddFeeMultiple",
        "DriverAppendWeightMoneyMultiple", "DriverAppendWaitMoneyMultiple",
        "DriverAppendDistanceMoneyMultiple",
        "StartFeePriceRule", "UserPriceRule", "UserOverstepRule", "UserDistancePriceWayText",
        "DriverPriceRule", "DriverOverstepRule", "DriverDistancePriceWayText",
        "MerchantMultPriceRule", "MerchantMultPriceOverstepRule",
        "DriverMultPriceRule", "DriverMultPriceOverstepRule",
        "UserWayPointServiceFee", "DriverWayPointServiceFee",
        "SpecialNightAddFeeMultiple", "SpecialAddFeeMultiple",
    ],
}

# ---------------- 计价政策（等级属性）解码 ----------------
# gradePolicyCity / gradePolicyKa 的 Data 为政策项数组 [{Title, ExtendValue, ControlOptions(JSON串)}]，
# 按 ControlOptions.type 解码为「政策项→配置值」，移植自 NewCityAdmin BaseGradePolicy/index.vue。
POLICY_KEYS = {"gradePolicyCity", "gradePolicyKa"}


# ================= 基础工具 =================
def _num(v):
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except Exception:
        return None


def _scalar(v):
    """dict/list -> JSON 串；其余原样。"""
    if isinstance(v, (dict, list)):
        try:
            return json.dumps(v, ensure_ascii=False)
        except Exception:
            return str(v)
    return v


def _fmt_time(v):
    s = str(v)
    if not s.lstrip("-").isdigit():
        return v
    n = int(s)
    if len(s.lstrip("-")) == 13:
        n //= 1000
    if 1000000000 <= n <= 4000000000:
        try:
            return datetime.datetime.fromtimestamp(n).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return v
    return v


# ================= 计价规则解码（移植 BasePriceRule） =================
def _unit(row):
    return "分钟" if str(row.get("SendType", "")) == "4" else "公里"


def _special(row):
    g = _num(row.get("Grade", 0))
    if g == -100:
        return True, "上浮"
    if g == -200:
        return True, "下浮"
    return False, ""


def _expand(s):
    out = []
    if s in (None, ""):
        return out
    for seg in str(s).split(","):
        if "|" in seg:
            d, v = seg.split("|", 1)
            out.append((d.strip(), v.strip()))
    return out


def _ratio_map(row, field):
    src = RATIO_SRC.get(field)
    m = {}
    if src and row.get(src):
        for d, v in _expand(row[src]):
            m[d] = v
    return m


def _unit_price(val, row, ratio=""):
    sp, name = _special(row)
    if sp:
        prefix = "%s%s%%，预计" % (name, ratio) if ratio != "" else "%s，预计" % name
    else:
        prefix = ""
    return "%s%s元" % (prefix, val)


def decode_price_rule(field, val, row):
    if val in (None, ""):
        return val
    st = str(row.get("SendType", ""))
    if field in LADDER or field in MULT:
        if st in ("5", "7", "15"):          # 就近买 / 来回单等：一口价
            return "%s元" % val
        unit = "公里" if field in MULT else _unit(row)
        rmap = _ratio_map(row, field) if field in LADDER else {}
        items = _expand(val)
        if not items:
            return val
        return "、".join("%s%s内%s" % (d, unit, _unit_price(v, row, rmap.get(d, "")))
                         for d, v in items)
    if field in STARTFEE:
        a = str(val).split("|")
        if len(a) >= 2:
            return "%s%s内，价格%s" % (a[0], _unit(row), _unit_price(a[1], row))
        return val
    if field in OVERSTEP:
        if st == "4":
            return "超出时间后，每%s分钟加价%s元" % (row.get("QueueTimeUnitInterval", ""), val)
        a = str(val).split("|")
        if len(a) >= 2:
            return "超出范围后，每%s%s加价%s" % (a[0], _unit(row), _unit_price(a[1], row))
        return val
    if field in OVERSTEP_KM:
        a = str(val).split("|")
        if len(a) >= 2:
            return "超出范围后，每公里加价%s元" % a[1]
        return val
    return val


# ================= 值格式化调度 =================
def _decode_enum(field, val, enums):
    """按 enums[field] 把编码值转中文；无法匹配则原样返回。兼容 0 / "0" / "0.0"。"""
    m = enums.get(field)
    if not m:
        return val
    key = str(val).strip()
    if key in m:
        return m[key]
    n = _num(val)
    if n is not None and str(int(n)) in m:
        return m[str(int(n))]
    return val


def _format_value(field, val, row, money_fields, enums=None):
    if val is None:
        return ""
    if field in _CODED:
        return decode_price_rule(field, val, row)
    if enums and field in enums:
        return _decode_enum(field, val, enums)
    if field in ENUMS:
        return _decode_enum(field, val, ENUMS)
    if isinstance(val, bool):
        return "是" if val else "否"
    if field in money_fields:
        n = _num(val)
        if n is not None:
            return "¥%.2f" % n
    if isinstance(val, (dict, list)):
        return _scalar(val)
    if field.endswith(("Time", "Date", "At")):
        return _fmt_time(val)
    return val


def label_for(key, field):
    if not field:
        return field
    spec = SPECS.get(key, {})
    return spec.get("labels", {}).get(field) or LABELS.get(field, field)


def prepare_columns(key, columns):
    """聚合层在 max_cols 截断前调用：先剔除隐藏列、把 force 字段提前，
    避免重要列（如加价类型 MoneyType）被列数上限截掉。异常时原样返回。"""
    try:
        spec = SPECS.get(key, {})
        cols = list(columns)
        hide = set(spec.get("hide", []))
        force_list = spec.get("force", []) or []
        force = set(force_list)
        wl = spec.get("columns")
        wl_flat = set()
        if wl:
            for item in wl:
                wl_flat.update(item if isinstance(item, list) else [item])
        hidden = (_hidden_with_text(set(cols)) | hide) - force - wl_flat
        rest = [c for c in cols if c not in hidden]
        if wl:                       # 白名单制：白名单列按声明顺序置顶（候选组取第一个命中），其余殿后
            head = []
            for item in wl:
                cands = item if isinstance(item, list) else [item]
                hit = next((c for c in cands if c in rest), None)
                if hit:
                    head.append(hit)
            tail = [c for c in rest if c not in wl_flat]
            return head + tail
        forced = [f for f in force_list if f in rest]   # 按 force 声明的顺序置顶
        return forced + [c for c in rest if c not in forced]
    except Exception:
        return list(columns)


def _hidden_with_text(present):
    """展示版优先，隐藏冗余原始字段：
      - 存在 XText/XName/XStr 就隐藏 X（如 EndTime 有 EndTimeStr 时隐藏 EndTime）；
      - 存在 XName 就隐藏 XId/XID（如 cityId 有 cityName 时隐藏）；
      - 存在 XNames 就隐藏 XIds（如 dynamicCrowdIds 有 dynamicCrowdNames 时隐藏）。
    """
    hidden = set(HIDDEN)
    for f in present:
        if not f.endswith(("Text", "Name", "Str", "Names")):
            for suf in ("Text", "Name", "Str"):
                if (f + suf) in present:
                    hidden.add(f)
                    break
        if f.endswith(("Id", "ID")) and (f[:-2] + "Name") in present:
            hidden.add(f)
        if f.endswith("Ids") and (f[:-3] + "Names") in present:
            hidden.add(f)
    return hidden


# ================= 列表美化 =================
def beautify_list(key, columns, rows):
    try:
        if not columns or not rows:
            return columns, rows
        spec = SPECS.get(key, {})
        money_fields = set(MONEY) | set(spec.get("money", []))
        enums = spec.get("enums")
        hide = set(spec.get("hide", []))
        force = set(spec.get("force", []))
        present = set(columns)
        if spec.get("columns"):
            wl = spec["columns"]
            fields = []
            for item in wl:                        # 白名单支持候选组：取第一个命中字段
                cands = item if isinstance(item, list) else [item]
                hit = next((c for c in cands if c in present and c not in hide), None)
                if hit:
                    fields.append(hit)
            if not fields:                       # 白名单一个都没命中 -> 退回通用
                fields = [c for c in columns if c not in ((_hidden_with_text(present) | hide) - force)]
        else:
            hidden = (_hidden_with_text(present) | hide) - force
            fields = [c for c in columns if c not in hidden]
        new_cols, used, f2l = [], set(), {}
        for f in fields:
            lab = label_for(key, f)
            base, i = lab, 2
            while lab in used:
                lab = "%s(%d)" % (base, i)
                i += 1
            used.add(lab)
            f2l[f] = lab
            new_cols.append(lab)
        new_rows = []
        for r in rows:
            nr = {}
            for f in fields:
                nr[f2l[f]] = _format_value(f, r.get(f), r, money_fields, enums)
            new_rows.append(nr)
        return new_cols, new_rows
    except Exception:
        return columns, rows


# ================= 详情美化（转「字段/值」两列） =================
def beautify_detail(key, data):
    try:
        if not isinstance(data, dict) or not data:
            return None, None
        money_fields = set(MONEY) | set(SPECS.get(key, {}).get("money", []))
        enums = SPECS.get(key, {}).get("enums")
        hide = set(SPECS.get(key, {}).get("hide", []))
        force = set(SPECS.get(key, {}).get("force", []))
        present = set(data.keys())
        hidden = (_hidden_with_text(present) | hide) - force
        ordered = [f for f in DETAIL_ORDER.get(key, []) if f in present and f not in hidden]
        ordered_set = set(ordered)
        rest = [f for f in data.keys() if f not in hidden and f not in ordered_set]
        rows = []
        for f in ordered + rest:
            rows.append({"字段": label_for(key, f),
                         "值": _scalar(_format_value(f, data.get(f), data, money_fields, enums))})
        return ["字段", "值"], rows
    except Exception:
        return None, None


# ================= 计价政策解码（移植 BaseGradePolicy 的 handerPoliceTxt） =================
def _has_any(x, names):
    return any(n in x for n in names)


def is_policy_list(data):
    """是否为政策项数组：list[dict] 且含 Title 与 ControlOptions/ExtendValue（兼容大客小写键）。"""
    if not isinstance(data, list) or not data:
        return False
    if not all(isinstance(x, dict) for x in data):
        return False
    return any(_has_any(x, ("ControlOptions", "controlOptions", "ExtendValue", "extendValue")) for x in data) \
        and any(_has_any(x, ("Title", "title")) for x in data)


def extract_policy_items(data):
    """城市/大客两种计价政策返回 -> 统一拍平为政策项数组。
    城市：Data 直接是政策项数组（PascalCase）；
    大客：Data.policyDataList[*].policyAttrList[*]（camelCase）。非政策结构返回 []。"""
    if isinstance(data, list):
        return data if is_policy_list(data) else []
    if isinstance(data, dict):
        groups = data.get("policyDataList")
        if isinstance(groups, list):
            items = []
            for g in groups:
                if isinstance(g, dict):
                    items.extend(it for it in (g.get("policyAttrList") or []) if isinstance(it, dict))
            if items and is_policy_list(items):
                return items
    return []


def _parse_control_options(s):
    if not s or not isinstance(s, str):
        return None
    try:
        o = json.loads(s)
        return o if isinstance(o, dict) else None
    except Exception:
        return None


def _num_eq(a, b):
    try:
        return float(a) == float(b)
    except Exception:
        return str(a) == str(b)


# 政策项字段大小写兼容：城市 PascalCase / 大客 camelCase -> 统一为 PascalCase
_POLICY_FIELD_ALIASES = {
    "Title": ("Title", "title"),
    "ExtendType": ("ExtendType", "extendType"),
    "ControlKey": ("ControlKey", "controlKey"),
    "ExtendValue": ("ExtendValue", "extendValue"),
    "ControlOptions": ("ControlOptions", "controlOptions"),
}


def _norm_policy_item(item):
    out = {}
    for canon, names in _POLICY_FIELD_ALIASES.items():
        for n in names:
            if n in item and item[n] not in (None, ""):
                out[canon] = item[n]
                break
    return out


def _decode_policy_value(item):
    """按 ControlOptions.type 把 ExtendValue 解码成可读文本（对齐 handerPoliceTxt）。"""
    raw = item.get("ExtendValue")
    opts = _parse_control_options(item.get("ControlOptions"))
    if not opts:
        return "" if raw in (None, "") else str(raw)
    t = opts.get("type")
    if t == "switch":
        props = opts.get("props") or {}
        return "开启" if _num_eq(raw, props.get("trueValue", "1")) else "关闭"
    if t == "radio":
        for o in opts.get("options") or []:
            if _num_eq(o.get("value"), raw):
                return o.get("label", "")
        return "" if raw in (None, "") else str(raw)
    if t == "input":
        unit = opts.get("unint") or opts.get("unit") or ""
        return "" if raw in (None, "") else "%s%s" % (raw, unit)
    if t in ("select", "checkbox"):
        ids = [x for x in str(raw if raw is not None else "").split(",") if x != ""]
        options = opts.get("options") or []
        labels = []
        for x in ids:
            lab = next((o.get("label") for o in options if _num_eq(o.get("value"), x)), None)
            labels.append(lab if lab is not None else x)
        return ",".join(labels) if labels else "无"
    return "" if raw in (None, "") else str(raw)


# 计价政策 4 列紧凑布局：两两政策项并排（政策项/配置值/政策项/配置值）。
# 列用 {key,label} 描述——label 可重复（表头显示两个「政策项/配置值」），key 必须唯一（行字典键）。
_POLICY_COLS = [
    {"key": "政策项", "label": "政策项"}, {"key": "配置值", "label": "配置值"},
    {"key": "政策项_2", "label": "政策项"}, {"key": "配置值_2", "label": "配置值"},
]


def beautify_policy(data):
    """政策项数组 -> 4 列紧凑表（政策项/配置值 两两并排）。
    返回 (columns, rows)，columns 为 {key,label} 列表；异常时返回 (None, None) 让上层回退。"""
    try:
        items = []
        for item in data:
            if not isinstance(item, dict):
                continue
            n = _norm_policy_item(item)
            title = n.get("Title") or n.get("ExtendType") or n.get("ControlKey") or ""
            items.append((title, _decode_policy_value(n)))
        rows = []
        for i in range(0, len(items), 2):
            left = items[i]
            right = items[i + 1] if i + 1 < len(items) else ("", "")
            rows.append({"政策项": left[0], "配置值": left[1],
                         "政策项_2": right[0], "配置值_2": right[1]})
        return list(_POLICY_COLS), rows
    except Exception:
        return None, None
