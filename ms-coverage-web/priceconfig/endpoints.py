# -*- coding: utf-8 -*-
"""计价配置接口注册表。

数据全部来自用户抓包确认的 curl（见 计价配置查询_待填信息.xlsx）。
参数中的占位符在 aggregator.render_params 里用上下文替换：
  {cityId} {userId} {userIdStr} {gradeId} {mobile} {yyyyMM} {yyyy_MM} {pageSize} {dynUserType}
仅「你的选择=是」的项被纳入；user/merchant 走 city 域，ka 额外走 ka 域。
"""

# ---------- 分类展示顺序 ----------
CATEGORY_ORDER = [
    "账户信息", "计价规则", "计价政策", "加价奖励", "加油包活动",
    "服务费", "服务费补贴活动", "限时补贴活动", "保价活动",
    "优惠折扣限制", "渠道竞价配置", "开放平台限流政策", "账户优惠券",
]

# ---------- 账户/用户属性解析（决定余额、等级、gradeId、手机号） ----------
# pick: 展示字段 -> 响应中候选键（大小写/命名不确定，逐个尝试）
_PICK_USER = {
    "余额": ["AccountMoney", "accountMoney", "Balance", "balance"],
    "用户等级": ["GradeText", "gradeText", "GradeName", "gradeName"],
    "等级值": ["Grade", "grade"],
    "等级ID(GradeId)": ["GradeId", "gradeId"],
    "账户状态": ["AccountStatusText", "accountStatusText", "AccountStatus", "accountStatus"],
    "注册城市": ["RegCity", "regCity", "CityName", "cityName"],
    "手机号": ["Mobile", "mobile", "Phone", "phone", "Tel", "tel", "LinkPhone", "linkPhone"],
}

RESOLUTION = {
    "user": [
        # 完整手机号：userDetail 返回的 Mobile 已被服务端脱敏(131****1001)，
        # 改用 getMobileById(accountType=1=用户) 取明文；optional 表示失败不报错、回退脱敏号
        {"key": "userMobile", "name": "完整手机号", "domain": "city", "method": "GET", "optional": True,
         "path": "/api/bgcommondata/accountinfo/getMobileById", "ctype": "get",
         "params": {"accountId": "{userIdStr}", "accountType": "1"},
         "pick": {"手机号": ["userPhone", "mobile", "Mobile", "phone"]}},
        {"key": "userDetail", "name": "用户详情/余额", "domain": "city",
         "path": "/api/middleuser/manager/ordinary/userDetail", "ctype": "form",
         "params": {"id": "{userId}", "BusinessCodeType": "10"}, "pick": _PICK_USER},
    ],
    "merchant": [
        {"key": "merchantMobile", "name": "完整手机号", "domain": "city", "method": "GET", "optional": True,
         "path": "/api/bgcommondata/accountinfo/getMobileById", "ctype": "get",
         "params": {"accountId": "{userIdStr}", "accountType": "1"},
         "pick": {"手机号": ["userPhone", "mobile", "Mobile", "phone"]}},
        {"key": "merchantDetail", "name": "商户详情/余额", "domain": "city",
         "path": "/api/UserServiceCenter/user/merchant/deatil", "ctype": "form",
         "params": {"id": "{userId}", "BusinessCodeType": "10"}, "pick": _PICK_USER},
    ],
    "ka": [
        {"key": "kaUserDetail", "name": "大客户详情/余额", "domain": "ka",
         "path": "/api/kamanager/user/userDetail", "ctype": "json",
         "params": {"userId": "{userId}"},
         "pick": {
             "余额": ["accountMoney", "AccountMoney", "balance"],
             "账户状态": ["accountStatus", "AccountStatus"],
             "注册城市": ["cityName", "CityName"],
             "手机号": ["mobile", "Mobile", "phone", "Phone", "linkPhone", "LinkPhone"],
         }},
        {"key": "kaPriceDetail", "name": "大客户计价等级", "domain": "ka",
         "path": "/api/kamanager/user/priceDetail", "ctype": "json",
         "params": {"cityId": "{cityId}", "gradeType": 0, "userId": "{userIdStr}"},
         "pick": {
             "用户等级": ["gradeName", "GradeName"],
             "等级值": ["grade", "Grade"],
             "等级ID(GradeId)": ["gradeId", "GradeId"],
         }},
    ],
}

# ---------- 优惠券 form 模板（dynamic=coupon/coupon_ka 时用） ----------
_COUPON_TAIL = {
    "PageNumber": "1", "PageSize": "{pageSize}", "CityID": "-999",
    "DiscountType": "-999", "Code": "", "GroupCode": "", "UserID": "",
    "Mobile": "{mobile}", "OrderId": "", "Discount": "", "Amount": "",
    "UseDate": "", "GetDate": "", "ExpireDate": "", "Status": "0",
    "ServiceType": "-999", "OperaterName": "", "DataType": "0", "HistoryDate": "",
    "Id": "", "TransportType": "-999", "FirstOrderLimit": "-999", "DeliveryType": "-999",
}
COUPON_PARAMS = {
    "coupon": dict({"UserType": "-999", "ComeFrom": "-999"}, **_COUPON_TAIL),
    "coupon_ka": dict({"UserType": "3", "ComeFrom": "3"}, **_COUPON_TAIL),
}

ALL = ["user", "merchant", "ka"]

# ---------- 计价配置查询端点（你的选择=是） ----------
ENDPOINTS = [
    # 加价奖励
    {"key": "nightAddFee", "name": "夜间加价", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/nightAddFeeRule/GetNightAddFeeList", "ctype": "form",
     "params": {"cityId": "{cityId}", "userType": "-1", "userGrade": "-1",
                "pageNumber": "1", "pageSize": "{pageSize}"}, "usertypes": ALL},
    {"key": "specialNightAddFee", "name": "特殊夜间加价", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/specialNightAddFee/GetRuleNameList", "ctype": "form",
     "params": {"cityId": "{cityId}", "serviceType": "20"}, "usertypes": ALL},
    {"key": "goodsWeightAddFee", "name": "物品重量加价", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/goodsWeightAddFee/GetDataList", "ctype": "form",
     "params": {"CityID": "{cityId}", "position": "0", "goodsCategory": "-999", "state": "1",
                "Name": "", "Money": "[]", "pageNumber": "1", "pageSize": "{pageSize}"}, "usertypes": ALL},
    {"key": "crossRiver", "name": "跨江加价", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/crossRiver/GetData", "ctype": "form",
     "params": {"CityId": "{cityId}", "Type": "-999", "State": "1", "Name": "",
                "PageNumber": "1", "PageSize": "{pageSize}"}, "usertypes": ALL},
    {"key": "fareRuleAddFee", "name": "范围加价", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/fareRuleAddFee/GetFareRuleList", "ctype": "form",
     "params": {"token": "null", "cityId": "{cityId}", "sendType": "-999", "userType": "-1",
                "userGrade": "-1", "RuleType": "3", "PageNumber": "1", "PageSize": "{pageSize}"}, "usertypes": ALL},
    {"key": "rangeAddFeeLimit", "name": "范围加价限制", "category": "加价奖励", "domain": "city",
     "path": "/api/v1/orderPrice/rangeAddFeeLimit/queryList", "ctype": "json",
     "params": {"cityId": "{cityId}", "pageNumber": 1, "pageSize": "{pageSize}", "state": 1}, "usertypes": ALL},
    {"key": "transportAddFee", "name": "交通工具加价", "category": "加价奖励", "domain": "city",
     "path": "/api/baseservice/baseconfig/commonConfig/queryTransportList", "ctype": "json",
     "params": {"cityId": "{cityId}", "transportType": -999, "transportSpec": -999,
                "showState": 1, "pageNum": 1, "pageSize": "{pageSize}"}, "usertypes": ALL},

    # 计价规则
    {"key": "userOrderPriceRule", "name": "用户基础计价规则", "category": "计价规则", "domain": "city",
     "path": "/api/v1/orderPrice/userOrderPriceRule/GetUserOrderPriceRuleList", "ctype": "form",
     "params": {"CityID": "{cityId}", "UserType": "{priceUserType}", "ServiceType": "20", "SendType": "{sendType}",
                "ID": "", "GradeId": "{gradeId}", "Grade": "{grade}", "PageNumber": "1",
                "PageSize": "{pageSize}", "DeliveryTimeType": "0"},
     "usertypes": ALL, "requires": ["gradeId"],
     "detail": {"path": "/api/v1/orderPrice/userOrderPriceRule/GetUserOrderPriceRuleListDetail",
                "ctype": "form", "idField": "ID", "params": {"ID": "{id}"}},
     "note": "按 用户类型(UserType 0用户/1商户/3大客) + 等级ID(GradeId) + 城市(CityID) 查询；卡片内可切换订单类型 sendType(默认帮我送0)；点行内「详情」看完整计价规则(UserPriceRule/DriverPriceRule/StartFeePriceRule 等)"},

    # 加油包活动
    {"key": "priorityAddFeeActivity", "name": "接单加油包活动", "category": "加油包活动", "domain": "city",
     "path": "/api/v1/orderPrice/priorityAddFeeActivity/queryPageList", "ctype": "json",
     "params": {"id": "", "cityId": "{cityId}", "activityMonth": "{yyyyMM}", "state": 1,
                "pageNumber": 1, "pageSize": "{pageSize}"}, "usertypes": ALL},
    {"key": "priorityAddFee", "name": "加油包单均标准", "category": "加油包活动", "domain": "city",
     "path": "/api/v1/orderPrice/priorityAddFee/queryPageList", "ctype": "json",
     "params": {"cityId": "{cityId}", "ruleId": "", "pageNumber": 1, "pageSize": "{pageSize}"}, "usertypes": ALL,
     "note": "仅展示被本月加油包活动(priorityAddFeeActivity)引用的单均标准（活动→人群→单均标准 addFeeRule）；本月无加油包活动则不展示此卡片"},

    # 服务费
    {"key": "serviceCharge", "name": "服务费(ServiceCharge)", "category": "服务费", "domain": "city",
     "path": "/api/v1/orderPrice/serviceCharge/getList", "ctype": "json",
     "params": {"pageNum": 1, "pageSize": "{pageSize}", "cityId": "{cityId}", "secondaryAgentId": -999,
                "userType": -999, "sendType": 0, "status": 1, "lastUpdateTime": ""}, "usertypes": ALL},

    # 服务费补贴活动
    {"key": "serviceFeeSubsidy", "name": "平台服务费补贴", "category": "服务费补贴活动", "domain": "city",
     "path": "/api/v1/orderPrice/serviceFeeSubsidy/getList", "ctype": "json",
     "params": {"pageNum": 1, "pageSize": "{pageSize}", "cityId": "{cityId}", "name": "", "sendType": 0,
                "status": 1, "operater": "", "onlyCreate": 0, "updateTime": "", "startTime": ""}, "usertypes": ALL},

    # 限时补贴活动
    {"key": "timeSubsidyActivity", "name": "限时补贴活动", "category": "限时补贴活动", "domain": "city",
     "path": "/api/v1/orderPrice/timeSubsidyActivity/listByPage", "ctype": "json",
     "params": {"pageSize": "{pageSize}", "pageNum": 1, "cityIdList": ["{cityId}"], "id": "",
                "activityMonth": "{yyyy_MM}", "status": 1, "onlyMyData": False, "operater": ""}, "usertypes": ALL},
    {"key": "timeSubsidyBudget", "name": "限时补贴预算", "category": "限时补贴活动", "domain": "city",
     "path": "/api/v1/orderPrice/timeSubsidyActivityBudget/listByPage", "ctype": "json",
     "params": {"pageSize": "{pageSize}", "pageNum": 1, "cityIdList": ["{cityId}"], "id": "",
                "month": "{yyyy_MM}", "applyStatus": 3, "onlyMyData": False}, "usertypes": ALL},
    {"key": "timeSubsidyRule", "name": "单均补贴标准", "category": "限时补贴活动", "domain": "city",
     "path": "/api/v1/orderPrice/timeSubsidyRule/listByPage", "ctype": "json",
     "params": {"pageSize": "{pageSize}", "pageNum": 1, "cityId": "{cityId}", "id": "",
                "onlyMyData": False}, "usertypes": ALL,
     "note": "入参已与后台 TimeSubsidyRuleQueryParams 对齐；若报 'Set value of [subsidyRule] error!' 为服务端 DTO 转换异常（该城市有规则数据时触发），非查询参数问题"},

    # 保价活动
    {"key": "insureFeeActivity", "name": "保价活动(启用中)", "category": "保价活动", "domain": "city",
     "path": "/api/userbusinessmanager/insureFeeActivity/list", "ctype": "json",
     "params": {"pageNum": 1, "pageSize": "{pageSize}", "cityId": "{cityId}", "name": "",
                "terminalType": -999, "activityState": 1, "beginTimeStar": "", "beginTimeEnd": ""},
     "usertypes": ALL, "note": "无启用活动则显示无配置；启用活动的人群见返回字段 crowdLimit"},

    # 优惠折扣限制
    {"key": "merchantDiscountLimit", "name": "商户折扣限制", "category": "优惠折扣限制", "domain": "city",
     "path": "/api/v1/orderPrice/merchantDiscountLimit/list", "ctype": "json",
     "params": {"pageNum": 1, "pageSize": "{pageSize}", "cityId": "{cityId}", "userId": "{userId}",
                "state": 1}, "usertypes": ALL},

    # 渠道竞价配置
    {"key": "multiChannelBidding", "name": "多渠道竞价城市配置", "category": "渠道竞价配置", "domain": "city",
     "path": "/api/v1/orderPrice/multiChannelBiddingPriceCityConfig/list", "ctype": "json",
     "params": {"pageNum": 1, "pageSize": "{pageSize}", "followChannel": None, "cityId": "{cityId}",
                "status": 1}, "usertypes": ALL},
    {"key": "channelPriceRuleConfig", "name": "渠道计价规则配置", "category": "渠道竞价配置", "domain": "city",
     "path": "/api/v1/orderPrice/channelPriceRuleConfig/list", "ctype": "json",
     "params": {"pageSize": "{pageSize}", "followChannel": None, "platformCode": None, "cityId": "{cityId}",
                "expressType": None, "status": 1, "pageNumber": 1}, "usertypes": ALL},
    {"key": "dynamicCommission", "name": "动态佣金", "category": "渠道竞价配置", "domain": "city",
     "path": "/api/v1/orderPrice/dynamicCommission/getRuleList", "ctype": "json",
     "params": {"cityId": "{cityId}", "state": -999, "userType": "{dynUserType}", "pageNum": 1,
                "pageSize": "{pageSize}", "ruleName": "", "userGradeId": None}, "usertypes": ALL},

    # 开放平台限流政策
    {"key": "openApiOrderLimit", "name": "开放平台限流规则", "category": "开放平台限流政策", "domain": "city",
     "path": "/api/openApi/orderLimitRule/queryByPage", "ctype": "json",
     "params": {"pageNumber": 1, "pageSize": "{pageSize}", "cityId": "{cityId}", "ruleType": 1,
                "state": 1, "appId": None, "userId": None}, "usertypes": ALL},

    # 计价政策（依赖解析出的 gradeId）
    {"key": "gradePolicyCity", "name": "计价政策(城市等级属性)", "category": "计价政策", "domain": "city",
     "path": "/api/newcity/Dic/UserGrade/GetUserGradeAttributeList", "ctype": "json",
     "params": {"ID": "{gradeId}", "ServiceType": 20, "ActionType": 1, "DeliveryTimeType": 0},
     "usertypes": ["user", "merchant"], "requires": ["gradeId"],
     "note": "服务类型=直送(ServiceType=20)；已按后台规则解码为「政策项→配置值」(开关→开启/关闭、单选/多选→选项文本、输入→值+单位)，4列紧凑并排展示"},
    {"key": "gradePolicyKa", "name": "计价政策(大客计价应用)", "category": "计价政策", "domain": "ka",
     "path": "/api/configcenter/pricegrade/application/detail", "ctype": "json",
     "params": {"id": "{gradeId}", "calcGradeType": 0}, "usertypes": ["ka"], "requires": ["gradeId"]},

    # 账户优惠券（dynamic 构建参数）
    {"key": "coupon", "name": "账户优惠券(可用)", "category": "账户优惠券", "domain": "city",
     "path": "/api/coupon/manager/couponList/detailList", "ctype": "form",
     "dynamic": "coupon", "usertypes": ["user", "merchant"]},
    {"key": "couponKa", "name": "账户优惠券(可用)", "category": "账户优惠券", "domain": "ka",
     "path": "/api/coupon/manager/couponList/detailList", "ctype": "form",
     "dynamic": "coupon_ka", "usertypes": ["ka"]},
]
