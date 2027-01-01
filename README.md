# 哐当哐当 · RAIL MAP (`kuangchi-rail-planner`)

**全离线中国铁路行程方案规划与探索工具 + AI Agent Skill**

覆盖全国 **3,297 座 12306 客运站**、**479 条高铁与普速干支线**、**239,233 条直达 OD 路线** 与 **10,000+ 条 12306 真实票价校准**，毫秒级完成多达 10 次中转的全网最低价拼票、同城换站规划与预算/耗时可达范围探索，并内置轻量按需 **12306 实时余票、起售时间与多段换乘衔接核验**。

- **桌面端 & 手机端交互地图**：纯静态 HTML，打开即用，零后端、零 API Key，支持 GitHub Pages 直接托管。
- **AI Agent Skill**：原生适配 **Antigravity**、**Claude Code**、**Cursor**、**Codex**、**Gemini CLI**，纯 Python 3 标准库（零第三方依赖），附 Windows PowerShell 5.1 离线兜底脚本。

---

## 核心特性

### 1. 行程方案（多中转拼票 & 路线对比）
- **最多支持 10 次中转**：突破常规购票软件仅支持 1 次中转的限制，支持高铁 / 动集 / 普速混搭或单一车类筛选。
- **智能换乘惩罚与同城换站**：内置同站换乘惩罚（+35 分钟）与同城换站距离/时间约束（直线 ≤ 20 km，+60 分钟），自动高亮同城换站节点。
- **独立行程卡片 + 轨线导航地图**：一眼对比直达最低价、全网最低拼票价、省钱幅度与逐程明细，点击卡片即时在地图高亮对应真实铁路轨线。

### 2. 探索（预算 + 耗时可达范围）
- 输入出发城市或指定车站，按**预算上限（元）**、**耗时上限（小时）**、**最大中转次数**与**车类**实时框出全国可达范围。
- 手机端自动适配底部弹出抽屉与下拉展开地图交互，点击任意可达站点可直接一键跳转至「行程方案」展开全部中转组合。

### 3. AI Agent 对话规划 + 按需 12306 实时核票
直接用自然语言向你的 AI 助手提问：
- **预算 / 耗时探索（100% 离线）**：
  - *"从上海出发，预算 100 元、2 小时内坐火车能去哪些地方？"*
  - *"从成都出发，50 元以内、3 小时内能去哪？顺便看看 1 次中转能解锁哪些冷门城市。"*
- **低价拼票 / 路线对比（100% 离线）**：
  - *"哈尔滨到贵阳怎么坐最便宜？对比一下直达、最便宜、最快和性价比方案。"*
  - *"从一面坡站到蒙自站，允许 2~3 次中转，有什么路线？"*
- **实时 12306 余票与换乘排期（按需联网）**：
  - *"按方案 1，帮我查 2027 年 1 月 2 日 12306 实时车次、余票和换乘等待时间。"*

---

## 快速使用

### 方式 A：直接打开网页版（无需安装）
1. **国内高速直连（推荐）**：**https://kuangdangrail.cn**（支持电脑端与手机端直接打开）。
2. **GitHub Pages 备用**：**https://diotiz.github.io/kuangchi-rail-planner/**。
3. **本地离线打开**：克隆仓库后直接用浏览器打开 `web/index.html` 即可（100% 离线运行）。

### 方式 B：作为 AI Agent Skill 安装

- **Antigravity（全局）**：
  ```bash
  git clone https://github.com/diotiz/kuangchi-rail-planner.git ~/.gemini/config/skills/china-railway-fare-map
  ```
- **Claude Code / Cursor / Codex（全局或项目级）**：
  ```bash
  git clone https://github.com/diotiz/kuangchi-rail-planner.git ~/.claude/skills/china-railway-fare-map
  ```

### 方式 C：命令行直接调用

```bash
# 1. 离线可达范围：上海（全市）出发，100 元以内，2 小时以内
python3 scripts/query_rail.py reach --from "上海" --max-price 100 --max-hours 2

# 2. 离线多中转路线规划：哈尔滨 → 贵阳，最多 2 次中转，允许同城换站
python3 scripts/query_rail.py plan --from "哈尔滨" --to "贵阳" --max-transfers 2 --allow-city-hop

# 3. 实时 12306 直达车次查询（默认精确匹配车站，加 --city 包含同城所有站）
python3 scripts/live_rail.py direct "上海" "嘉兴" --date 2027-01-02 --sort price --limit 10

# 4. 实时 12306 多段换乘衔接核验
python3 scripts/live_rail.py verify "一面坡" "长春" "昆明" "蒙自" \
  --date 2027-01-02 --earliest-dep 06:00 --min-transfer 20 --sort wait --limit 5
```

> 传入 `--save-map` 可将某次离线查询结果写入 `data/last-query.js`，随后打开 `web/index.html` 会自动定位并渲染该行程或范围；运行 `python3 scripts/query_rail.py reset-map` 可清空预载状态。

---

## 仓库结构

```text
kuangchi-rail-planner/
├── index.html                 # GitHub Pages 根目录跳转页 -> ./web/index.html
├── SKILL.md                   # AI Agent Skill 触发规则、参数规范与输出模板
├── README.md                  # 项目说明
├── LICENSE                    # MIT 开源协议
├── web/
│   └── index.html             # 「哐当哐当」桌面端 & 手机端离线交互地图
├── scripts/
│   ├── query_rail.py          # 跨平台 Python 3 离线规划引擎（零第三方依赖）
│   ├── query_rail.ps1         # Windows PowerShell 5.1 离线兜底引擎
│   └── live_rail.py           # 按需 12306 实时余票、起售时间与换乘核验脚本
├── references/
│   └── data-pipeline.md       # 2026 车次体系、区域计价规则与 12306 票价校准说明
└── data/                      # 全国离线铁路数据库（3,297 站、479 线、23.9 万直达 OD、Leaflet）
```

---

## 数据说明与免责声明

- **数据基准**：全国 12306 客运站与运行图票价模型更新至 **2026-12**（不含城市地铁、货运站及非公开旅游专列）。
- **票价参考**：10,000+ 条主要 OD 已按 12306 公开票价直接校准（涵盖香港西九龙、中老铁路、琼州海峡轮渡、新疆兰新高铁、广珠城际等特殊计价区段），其余区段采用分里程阶梯模型估算。动态折扣与浮动票价请以 12306 实时购票页面为准。
- **换乘耗时说明**：离线多中转展示的耗时为**纯乘车时间**（不含站内候车与同城换站交通时间），以便发掘高性价比冷门中转方案。实际购票前请使用 `scripts/live_rail.py` 或官方 12306 App 核实实时余票与合理换乘间隔。
- **合规声明**：`scripts/live_rail.py` 仅供个人低频、单线程核验使用（内置 0.8s 请求节流，遇风控立即停止），请勿用于批量爬取或任何自动化抢票用途。
