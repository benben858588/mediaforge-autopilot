# MediaForge — 自媒体自动化流水线

一句话：**给方向和主题，剩下的（选题→连载→文案→图集→审稿→发布→数据回采→调权）它自己闭环跑。**
你只在两件事上出现：扫码登录授权、偶尔审一条被拦下的稿子。

## 这个系统解决什么

做号最耗人的从来不是"写不好"，是**坚持不了**：每天要想选题、写文案、做图、排版、发布、看数据。
三天热度一过就断更。这套东西把这条链变成一条自动流水线，人只负责定方向和把关质量线。

## 30 分钟从零跑通

```powershell
# 1) 装依赖（会建虚拟环境 + 克隆开源发布器 social-auto-upload）
powershell -File scripts\install_sau.ps1

# 2) 配密钥：复制模板，填 ARK_API_KEY（火山方舟，每模型送约50万token免费额度）
copy config\.env.example config\.env
notepad config\.env

# 3) 改方向：把 accounts / content.series / content.seeds 换成你自己的赛道
notepad config\config.yaml

# 4) 体检：模型能不能调通、发布器在不在、目录权限对不对
.\.venv\Scripts\python.exe -m app.cli doctor

# 5) 各平台扫码登录（会弹出浏览器窗口，扫码后自动保存登录态到 cookies/）
powershell -File scripts\login.ps1 -Platform douyin
powershell -File scripts\login.ps1 -Platform xiaohongshu

# 6) 先演练再真发（dry_run 默认 true，不会真的发出去）
.\.venv\Scripts\python.exe -m app.cli cycle --platform xiaohongshu --count 2
# 看 data\runs\ 下的图集和文案满意了，再改 config 里 dry_run: false 真发
```

## 日常只有三件事

```powershell
.\.venv\Scripts\python.exe -m app.cli stock --platform xiaohongshu --count 4  # 备货：只出稿入库，不发
.\.venv\Scripts\python.exe -m app.cli review --show 5                          # 看待人工的稿
.\.venv\Scripts\python.exe -m app.cli report                                   # 今天发了啥、数据怎么样
```

挂上计划任务后，`scripts\schedule_install.ps1` 会让它每天自己转（早上备货、四个黄金时段投放、深夜回采数据+调权）。

## 内容主形态：图集（图文笔记）

抖音图文 / 小红书笔记吃图集，这条链最稳：文案模型写 → 本地排版引擎渲染成 PNG 卡片（封面带系列名+集数、内页分点、末页"下集预告"）→ 一次传 4-8 张。
**不用生图模型**：省额度、不会换脸、字号可控，而且平台对纯 AI 生图的审核更严。

## 连载为什么是核心

单条爆款留不住人。5 条主题线、每线 6 集，看完之一想看来之——关注率是散点的数倍。
落地靠三处一致性：封面顶栏标 `系列名 之N/总集数`；正文开头承接**库里上一篇真实标题**；结尾预告**下一集真实主题**。
一条线一次只推进一集，所以备货再快也不会把一条线一天发完（那等于提前断更）。

## 防编数字（重要）

模型最容易犯的错不是文笔差，是**编造亲历数据**——"我一个月发了 23 条、收藏率从 2.1% 涨到 4.6%"，而账号实际只发过 3 条。
这种稿子发出去，评论区一问就穿帮，人设直接崩。
所以：`_real_facts()` 会把**已发布条数 / 库存条数 / 后台回采均值**注入提示词，规定只有这份数据里的数字才许直接引用，其余必须写方法口径或标注估算；审稿第 6 项专门判"第一人称实测数据超过给定样本量 = 0 分"。

## 自我进化

每轮 `learn` 按真实回采数据算 reward，调六类策略臂的权重（angle/title_form/cover_style/slot/series/writer），
下一次生成时按 softmax 加权采样。平台改版导致抓取失效时，选择器集中在 `config/selectors.yaml`，改这一个文件即可，不用动代码。

## 已验证 / 未验证（说清楚，别踩）

- **已跑通真发**：抖音、小红书图文（含后台数据回采）
- **未接未测**：YouTube / X / TikTok / 视频号 / B站 —— 架构留了接口，但发布器和选择器都没验证过，别直接 enable
- 快手 sau 支持，但本流程未实测

## 目录

```
app/stages/    topic 选题 → copy 文案(含审稿) → visual 图集 → publish 发布 → metrics 回采 → learn 调权
config/        config.yaml 主配置 / selectors.yaml 平台选择器 / strategy.yaml 学习到的权重 / .env 密钥
data/          mediaforge.db 内容与指标库 / runs 每次产出 / logs 运行日志
tools/         social-auto-upload（开源发布器，install_sau.ps1 拉取）
scripts/       install_sau / login / run_cycle / schedule_install / debug_selectors
docs/          ARCHITECTURE.md 架构与扩展点
```
