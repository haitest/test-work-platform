# 接口速查台 — 交付说明

## 完成内容

将 `E:/知识库/raw/接口分析文档` 下的 6 个接口分析 md 文档，解析并搭建为一个**本地单文件 HTML 工作台**，用于快速查询接口信息。

- **数据源**：2 个服务、5 个 Facade、**142 个接口**（已自动去重 `PriceDiscountConfigFacade-api-full-analysis_WB.md` 备份文件）
- **部署方式**：本地单文件（数据内嵌、离线可用、不出本机，避免内部接口文档公网泄露）
- **存储方式**：纯只读查询，无个人写入数据，无需 localStorage

## 三个模块

1. **全局搜索**（核心）：顶部搜索框，支持按「接口名 / 中文名 / 请求路径 / 参数名 / 错误码 / 表名 / SQL」实时过滤，多关键词空格分隔 = AND 匹配，命中词高亮。
2. **分类浏览**：服务 → Facade → 接口 三级导航；PC 左侧树形目录，移动端顶部横向 chips；点击 Facade 查看该 Facade 的接口列表 + 元信息（数据库、全类名等）。
3. **接口详情**：点击接口展开全字段——调用链、请求参数、建议用例、涉及表、业务逻辑、测试断言 SQL、参数校验失败场景（错误码标红）、响应体示例，各分区可折叠，路径/方法名可一键复制。

## 文件清单

| 文件 | 说明 |
|---|---|
| `接口速查台.html` | **主交付物**，单文件工作台（数据内嵌） |
| `server.py` | 本地服务：托管 HTML + 提供 `/api/refresh` 一键更新接口（独立使用时才需要） |
| `start.bat` | 双击启动本地服务（自动开浏览器） |
| `parse.py` | 解析脚本：扫描 md → 生成 `api_index.json` |
| `build.py` | 构建脚本：把索引内联进模板 → 生成 HTML，并自动同步到 ms-coverage-web |
| `api_index.json` | 中间索引数据 |
| `template.html` | 工作台模板 |
| `verify.js` | 回归测试脚本（jsdom 冒烟自检） |

## 与 ms-coverage-web 整合（2026-09-09）

接口速查台已从 C 盘迁到 `D:/qa_tools/api-workbench/`，并整合进 `D:/qa_tools/ms-coverage-web/`（覆盖分析工具），做到**一个服务、一个端口**：

- ms-coverage-web 启动后（`python ms_coverage_web.py`，端口 9527），新增：
  - **`/lookup` 路由**：直接返回接口速查台页面（读取同目录 `lookup.html`）
  - **`/api/refresh` 路由**：一键更新接口（调用 api-workbench 的 parse.py + build.py）
  - **覆盖结果表「分析」列**：每行加「查看分析」链接，点击跳到 `/lookup?q=方法名` 自动检索该接口
- 接口速查台支持 `?q=` URL 参数自动搜索（打开即定位）
- `build.py` 每次构建会同步一份 `lookup.html` 到 ms-coverage-web 目录

**使用方式**：

```bash
cd D:/qa_tools/ms-coverage-web
python ms_coverage_web.py
# 浏览器访问 http://localhost:9527
# 左侧导航：场景用例分析 / 接口速查 两个视图切换
# 覆盖结果表点「查看分析」→ 右侧抽屉展开接口详情，按钮变「点击收起」
# 接口文档变更后：在「接口速查」页点右上角闪电按钮，或重跑 parse.py + build.py
```

**数据流**：`E:/知识库/raw/接口分析文档/*.md` → `parse.py` → `api_index.json` → `build.py` → `lookup.html`（内嵌数据，由 9527 服务托管）

## 一键更新（页面右上角闪电按钮）

页面右上角有**闪电形状的「更新」按钮**，点击后自动重新扫描 md 文档、刷新索引、重新烧录。

- **通过 ms-coverage-web（9527）的 /lookup 访问**：闪电按钮调用 9527 的 `/api/refresh`，直接更新（推荐）。
- **独立使用（server.py，8765）**：闪电按钮调用 8765 的 `/api/refresh`。
- **文件模式**（直接双击 HTML）：按钮会提示需先启动服务。

## 如何更新数据（接口文档变更后）

方式一（推荐）：通过 ms-coverage-web 的 /lookup 页面，点右上角闪电按钮。

方式二（命令行手动，在 api-workbench 目录）：

```bash
python parse.py   # 重新解析 md → 索引
python build.py   # 重新烧录 → 生成 HTML + 同步 lookup.html
```

## 已验证

- 内联 JS 语法通过 vm 编译；JSON 数据完整（142 接口）
- jsdom 运行时冒烟：数据加载、统计、导航、列表、搜索、详情展开、闪电按钮渲染全部正常，无运行时错误
- 本地服务端到端：`POST /api/refresh` 真实执行解析+烧录并返回 `{"ok":true,"stats":{"apis":142}}`
- 与 ms-coverage-web 整合端到端（2026-09-09 复验）：
  - `GET /` 返回新版首页（含「分析」列 + `lookup-link` 样式）
  - `GET /lookup` 返回接口速查台页面（200，含 `searchInput`/`readQuery`/`__API_DATA__`）
  - `GET /lookup?q=updateRobOrderNum` 返回 200，jsdom 验证搜索框被自动填充、命中 1 个接口、无运行时错误
  - `GET /api/config` 正常返回配置
  - ⚠️ 排查记录：验证时曾误报 404/旧版，根因是 9527 端口被一个旧服务进程占用（PID 42740），请求打到了旧进程；进程退出后恢复正常

## 工作台化改造（2026-09-09 下午）

按用户三项需求对 ms-coverage-web 首页做了 UI 重构：

1. **标题**：`<title>` 与左侧品牌区改为「自动化测试工作台」，coverage 视图内 h1 改为「场景用例分析」。
2. **左侧导航**：整页改为 `左侧 sidebar + 主内容区` 布局，两个菜单「场景用例分析」「接口速查」切换；「接口速查」用 iframe 嵌 `/lookup`（保持接口速查台独立文件 + 闪电更新机制不变）。
3. **右侧抽屉**：覆盖结果表「查看分析」从跳转链接改为按钮，点击调 `/api/lookup-detail?q=方法名&path=完整路径` 在右侧抽屉渲染接口详情（调用链/参数/用例/涉及表/业务逻辑/SQL/错误码标红/响应体），按钮文字切换「查看分析」↔「点击收起」，支持 ESC/遮罩/×关闭。

**新增服务端能力**：`do_GET` 加 `/api/lookup-detail` 路由 + `_lookup_detail`/`_format_lookup_detail` 方法（读 api-workbench 的 `api_index.json`，五级匹配：路径精确→方法名精确→路径末段→方法名包含→中文名包含）。

**关键改动文件**：`D:/qa_tools/ms-coverage-web/ms_coverage_web.py`（HTML_PAGE 字符串内的 CSS/HTML/JS + 服务端路由）。

### 踩坑（本轮）

- 在 Python 三引号字符串 `HTML_PAGE = """..."""` 里写 JS 的 `split('\n')`，`\n` 会被 Python 解释成真实换行符，导致 JS 语法错误（`Invalid or unexpected token`）。**在 Python 三引号里写 JS 反斜杠转义必须双写**（`'\\n'`、`'\\s'` 等），或用字符类 `[ \t]`/`[0-9]` 规避。本文件原有代码已用 `join('\\n')` 双写，新增代码需同样处理。

## ms-coverage-web 布局优化（2026-09-09 下午）

按用户反馈「场景用例分析页面布局怪怪的」，对首页布局做精简优化（**方案 A：紧凑专业版**，最小改动）：

- 主内容区：去掉 `max-width:900px; margin:0 auto`，改为自适应宽度（`max-width:1200px`，靠左对齐），消除 1280px+ 屏幕左右两侧大块空白。
- sidebar：宽度从 208px 缩到 188px，底部加 `.sidebar-foot` 填充（版本号 v1.0 + 「使用文档」链接到 WorkBuddy 文档），消除底部空旷感。
- 主内容区 padding 改为 `24px 28px`，左右更舒展。
- 顶部加 `.page-head` 页面头部条：左侧 h1「场景用例分析」+ subtitle（小字），右侧 actions 区放两个按钮（`⚙️ 配置` 折叠 MeterSphere 配置、`🔍 接口速查` 跳到 /lookup）。原 h1+subtitle 改为包入 `.page-head .head-left`，下方加 1px 分隔线。
- 统计卡片：数字字号 24px → 28px 加粗，padding 加到 `16px 14px`，加 `transition` 悬停阴影。**用 `:nth-child` 按位置自动染色左边条**（总端点=灰、已覆盖=绿、外部=橙、未覆盖=红、已废弃=灰、覆盖率=蓝），无需 JS 改动。

**改动文件**：`D:/qa_tools/ms-coverage-web/ms_coverage_web.py` 的 HTML_PAGE 字符串内的 CSS/HTML，约 30 行。

**验证**：
- py_compile 通过（-W error::SyntaxWarning 无警告）。
- 服务端 `GET /` 返回 200，含 `.page-head`/`.sidebar-foot`/`.foot-ver`/`.foot-link`/`:nth-child` 等新元素。
- jsdom 运行时：page-head 子元素（h1/subtitle/2 actions 按钮）、sidebar-foot（v1.0 + 文档链接）、stat-item×12 全部就位，无脚本错误（仅有 jsdom 不实现 fetch 的环境警告）。

## 整合字符串工具箱（2026-10-21）

把 `D:/qa_tools/sql-formatter/index.html`（SQL 转义 / JSON 格式化 / URL 编解码 三合一）接入工作台，作为第三个菜单。

### 改动

| 位置 | 改动 |
|---|---|
| `ms_coverage_web.py` 常量区 | 新增 `TOOLBOX_SOURCE`（`../sql-formatter/index.html`）与 `TOOLBOX_COPY`（同目录 `toolbox.html`） |
| `ms_coverage_web.py` 路由 | `GET /toolbox` → `_serve_toolbox()`，响应带 `Cache-Control: no-cache`，源文件改完刷新即生效 |
| 侧边栏 | 新增 `nav-toolbox`「字符串工具箱」；coverage 页 actions 区补一个 `🔧 字符串工具箱` 按钮 |
| 视图 | 新增 `view-toolbox`，用 iframe 嵌 `/toolbox`（`data-src` 懒加载，首次切进来才请求） |
| `switchNav()` | 支持 `toolbox`；用 `location.hash` 记录视图（`#lookup` / `#toolbox`），刷新后仍停在原视图，且不会被 `/lookup` 独立页路由截走 |
| 新增文件 | `start.bat`（双击启动 9527） |
| 工具箱侧 | 被 iframe 嵌入时检测 `window.self !== window.top`，自动加 `body.embed`：内部侧边栏收敛成顶部横条、隐藏品牌区与重复的工具名，避免双层侧边栏挤压 |

### 双源策略

服务端**优先读** `../sql-formatter/index.html`，读不到才回退同目录 `toolbox.html`。日常改工具箱只改源文件即可，不需要同步；`toolbox.html` 仅作独立部署时的兜底副本。

### 顺手修掉的原有问题

- `.brand` 16px 字体 + 188px 侧边栏 → 「自动化测试工作台」被挤成两行。改为 14.5px + `nowrap`。
- `.nav-item` 14px → 「场景用例覆盖分析」换行。侧边栏 188px→202px，字号 14→13.5px，加 `nowrap`。

### 验证

- `py_compile` 通过；`GET /`、`/lookup`、`/toolbox` 均 200。
- 首页含 3 处「字符串工具箱」入口（sidebar / actions 按钮 / 标题）。
- Edge headless 截图：`#toolbox` 视图内外层 sidebar 高亮正确、iframe 内顶部横条 tab 生效、无双层侧边栏挤压；coverage 视图布局未受影响。
- 重启前已确认 `/api/progress` 与 `/api/exec-progress` 均为 `idle`，无任务中断。

## 测试断言 SQL 多用例展示（2026-10-27）

用户反馈：部分接口的「测试断言 SQL」章节含多个用例（如 `StatsFreightDriverFacade` 的 TC-03~TC-06，每个用例对应不同 SQL），此前 `parse.py` 只提取**第一个**代码块，其余用例丢失。本次改造为按用例逐个展示。

### 改动

| 文件 | 改动 |
|---|---|
| `parse.py` | 新增 `extract_assert_sqls()`：按 `**TC-xx（...）**` 标题切分「测试断言 SQL」章节为多个 `{case, sql}`，输出新字段 `assertSqls`（数组）；`assertSql` 保留为全部 SQL 拼接（供搜索），兼容「单代码块无 TC 标题」旧格式 |
| `template.html` | 详情渲染改走 `assertSqlHtml(assertSqls)`，每个用例渲染 `.sql-case` 标题徽章 + 独立 `<pre>` 代码块；搜索索引纳入 `assertSqls` 的 case/sql；新增 `.sql-case` 样式 |
| `ms_coverage_web.py` | 首页右侧抽屉 `buildDetailHtml` 同步改遍历 `assertSqls`（含 `.sql-case` 样式 + 旧格式 `assertSql` 兜底） |

### 数据现状（本次重建后）

- 接口文档目录已扩充：**5 服务、24 Facade、263 接口**（新增 `uupt-middle-driverstats-service`、`uupt-middle-waybillprice`、`uupt-crowd-service` 等）。
- `StatsFreightDriverFacade.getDriverInfoForBackendManager` 的断言 SQL 正确解析为 4 个用例（TC-03/TC-04/TC-05/TC-06）。

### 验证

- `parse.py` 重建后 263 接口；目标接口 `assertSqls` 数量=4，case 标题与 SQL 内容完整。
- jsdom 交互（搜索 → 点击卡片 → 详情）：`.sql-case` 标签 ×4、TC-03~TC-06 全部命中、`${driverId}` 占位保留、无运行时错误。
- 首页抽屉 `buildDetailHtml`：assertSqls 渲染 4 个用例徽章 + 各自 SQL；旧格式（仅 `assertSql`）兜底正常。
- `py_compile`（-W error::SyntaxWarning）通过。

### 注意

- 新增服务（driverstats/waybillprice/crowd）在 `SERVICE_NAMES` 中无中文映射，界面暂显示英文目录名；如需中文名可在 `parse.py` 的 `SERVICE_NAMES` 补充。

## 修复：Controller 文档解析丢失（2026-11-03）

用户反馈：`接口分析文档/uupt-middle-orderprice-manager/` 新增 6 个子目录（backend/base/cityapp/copackage/innerservice/ka）、45 个 Controller 文档、256 个接口，但「接口速查—更新」后只读到 46 个。

### 根因（两个叠加）

1. **Facade 名提取只匹配 `Facade`，不支持 `Controller`**：`parse.py` 里 `re.search(r"([A-Za-z0-9]+Facade)", title)` 对 `XXXController 接口全量分析` 标题匹配不到，`facade_name` 变成空字符串。
2. **去重键为空导致互相覆盖**：`main()` 里 `if name not in facades_map or ...` 用 `name`（空串）作 key，同一目录下所有 Controller 文档（name 都=""）互相覆盖，每个目录只保留接口数最多的 1 个。base 33 个→剩 1（14 接口）、backend 2→1（6）、cityapp 2→1（4）、copackage 1、innerservice 3→1（3）、ka 4→1（14），合计恰好 **46**。

### 修复

| 文件 | 改动 |
|---|---|
| `parse.py` | ① Facade 名正则改为 `([A-Za-z0-9]+(?:Facade\|Controller))`；② `business_logic` 兼容「核心决策逻辑」别名（Controller 文档用此名）；③ `service_dir` 由 `basename(dirname(fp))` 改为 ROOT 相对路径第一级目录（避免 manager 的子目录 backend/base/... 被当成独立服务）；④ 二级子目录存入新字段 `module`；⑤ 去重 key 改为 `(module, name)`；⑥ `SERVICE_NAMES` 补全 6 个服务中文名 |
| `template.html` | `renderNav` 按 `module` 分组渲染（`.nav-module` 小标题 + 其下 Facade），chips 仍平铺；Facade 概览与详情 meta-tags 加「模块」标签；搜索索引纳入 `f.module` |
| `ms_coverage_web.py` | `_format_lookup_detail` 返回 `facade.module`；抽屉详情 meta 加「模块」标签 |

### 结果

- 接口数 **263 → 519**（新增 manager 的 256 个 Controller 接口全部纳入）。
- 服务数 5 → 6，Facade 数 24 → 69。
- manager 按 module 分组：base(33) / ka(4) / backend(2) / innerservice(3) / cityapp(2) / copackage(1)。

### 验证

- parse 后 6 服务 / 69 Facade / 519 接口；manager 45 Facade、256 接口、6 个 module 分组正确。
- jsdom：stats「6 服务 69 个 Facade 519 个接口」、`.nav-service`×6、`.nav-module`×6、`.nav-facet`×69；搜索 Controller 接口进详情，meta-tags 含「模块 base」标签；无运行时错误。
- 端到端：`GET /lookup` 200（含 519）、`/api/lookup-detail?q=GetUserOrderPriceRuleList` 返回 `module=base`、`service=订单价格中台-管理端`。
- `py_compile`（-W error::SyntaxWarning）通过。

### 经验

- 「接口文档多了却读到固定几个」这类症状，优先怀疑**解析器的名称提取正则 + 去重逻辑**：当所有文档的识别名都退化成同一空值时，去重会把它们压成一个。

## 集成加解密工具（2026-11-23）

用户需求：把 `D:/encryptionplatform`（各平台加解密 Java 代码库）的 `EncryptionUtil` **端侧加解密**集成到工作台，实现输入参数自动输出加密/解密结果，解密结果自动格式化。

### 技术路线

复用 Java 原代码（非重写），保证加解密结果与线上 100% 一致：

```
前端输入 → POST /api/crypto → Python subprocess 调 java CliMain → 返回结果 → 前端格式化展示
```

`EncryptionUtil` 共 8 组端侧加解密：小程序/ATS 工作流/后台/企业PC（AES/CBC/PKCS7，`前缀+token` 作 key）、APP（自定义 TEA）、跑男H5/用户H5/开放平台（DES/CBC/PKCS7，`t` 后 8 位作 key）。

### 改动

| 位置 | 改动 |
|---|---|
| `D:/encryptionplatform/src/main/java/com/uu/test/CliMain.java` | **新增**：命令行入口，stdin 读 JSON（endpoint/action/key/content），dispatch 到 EncryptionUtil 8 组方法，强制 UTF-8 输出 |
| `D:/encryptionplatform/lib/` | **新增**：bcprov / hutool / fastjson2 三个依赖 jar（从 maven 仓库复制，保持原始签名） |
| `D:/encryptionplatform/target/classes/` | `mvn compile` 编译产物（CliMain + EncryptionUtil 等） |
| `ms_coverage_web.py` 常量区 | 新增 `CRYPTO_BASE/CRYPTO_CLASSES/CRYPTO_LIB/CRYPTO_CP/CRYPTO_ENDPOINTS` |
| `ms_coverage_web.py` 服务端 | 新增 `_crypto()` 方法 + `POST /api/crypto` 路由（subprocess 调 `java -cp classes;lib/* com.uu.test.CliMain`） |
| `ms_coverage_web.py` 前端 | 左侧导航第 4 个 Tab「加解密工具」：端选择下拉、加/解密切换、密钥/内容输入、执行、结果区（解密自动格式化 JSON/URL，复制 + 原样/格式化切换） |

### 关键踩坑（Java 集成）

1. **fat jar 破坏 BouncyCastle 签名**：`mvn package` 打 `jar-with-dependencies` 后，AES/CBC/PKCS7Padding 报 `NoSuchAlgorithmException`。BC 是有签名 jar，重打包导致 provider 失效。**改用 `target/classes` + `lib/*` 原始签名 jar 的 classpath**，问题解决。
2. **EncryptionUtil 部分方法缺 `Security.addProvider`**：只有 miniApp/enterprisePc 方法内部注册了 BouncyCastle，其余 6 个端（workflow/backstage/dh5/uh5/openapi）没加，单独调用即报错。**在 CliMain 入口统一注册一次**（`if (Security.getProvider("BC") == null) Security.addProvider(...)`），不碰原代码。
3. **Windows Java 中文乱码**：CliMain 里强制 `System.setOut(new PrintStream(..., "UTF-8"))`。

### 前置条件

- 已执行 `cd D:/encryptionplatform && mvn compile`（生成 target/classes）；依赖 jar 已放 `lib/`。
- 若后续 `mvn clean` 清掉 target，需重新 `mvn compile`（`lib/` 不受影响）。

### 验证

- Java CLI：8 端加解密往返全部一致；`miniAppDecrypt` 已知样例解密结果 `{"orderId":"1822317587988615221",...}` 与代码注释一致。
- `py_compile` 通过；`/api/crypto` 端到端加密→解密往返正确、错误端返回友好提示。
- jsdom：crypto 函数定义、导航切换、`formatCrypto`（JSON 缩进/URL 解码/纯文本）、`showCryptoResult` 渲染、复制/切换按钮全部正常，无运行时错误（仅 jsdom 不实现 fetch 的环境警告）。


