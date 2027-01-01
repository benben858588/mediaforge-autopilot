# 实测踩坑清单（照着做能省两天）

这里每一条都是真实撞出来的，不是推测。部署或排障前先过一遍。

## 登录 / 发布器

1. **`sau <平台> login` 必须带 `--headed`。** 无头模式渲染不出二维码，表现为"命令跑完但没弹任何窗口"或超时。这是第一次部署最容易卡住的地方。
2. **`patchright install chromium` 走国内镜像必失败**（报 `Download failure code=1`）。用官方源；网络不通时挂代理再装，不要反复重试镜像地址。
3. **二维码会过期**（约 2 分钟）。过期不要重跑整条命令链，重新执行一次 login 取新码即可。
4. **登录态就是账号本身。** `tools/social-auto-upload/cookies/*.json` 含完整 session，拿到等于登录。不要截图、不要上传、不要发给任何"帮我看看"的对象。
5. 登录态失效的报错通常不直白，常见表现是发布卡在"等待页面元素"。**先看截图再看日志**：`data/runs/<run_id>/` 下有失败时的页面截图。

## 模型 / API

6. **方舟模型 ID 不能照抄文档。** 同一个模型名在不同账号可能是 404（实测 `doubao-seed-1-6-250615`、生图 `doubao-seedream-3-0-t2i-250415` 直接 404）。换模型前先带 key 请求 `GET /api/v3/models` 列一次。
7. **ark 返回空 content 不等于"非 JSON"**，常见原因是思考 token 把 max_tokens 预算吃满。要看 `finish_reason` 再决定是重试还是换下一个模型——本仓库已按这个逻辑处理。
8. **Anthropic 兼容网关缺 `user-agent: claude-cli/2.1.358 (external, cli)` 会返回 403 code 1010**（Cloudflare 按客户端指纹拦，不是鉴权失败）。排查时很容易误判成 key 错了。必须同时带 `anthropic-version: 2023-06-01`。
9. **审稿链 `max_tokens` 至少 2000**，给 800 时 deepseek 会返回空 content。
10. 模型会返回**被截断的 JSON**（正文写到一半没闭合）。不要直接判死：从后往前找可闭合位置补括号抢救（`repair_json()`），抢救失败再退模板。实测 sonnet 也偶尔 `body` 为空串、`slides` 被截成 0——需要按正文 `1./2./3.` 结构反推分页（`_slides_from_body()`），否则整篇退模板，质量断崖。

## 数据回采（最容易静默失效的一环）

11. **小红书列表页 `/creator/notes` 会跳 `/new/home`**，真实地址是 `/new/note-manager`。
12. **抖音发布页标题框 placeholder 已从「填写作品标题」改成「添加作品标题」**——凡是按可见文字定位的选择器，平台改版第一批就废。所有选择器集中在 `config/selectors.yaml`，改这一处，不要散在代码里。
13. 卡片选择器：抖音 `div[class*='creator-work-card__main']`，小红书 `.note-card`。
14. **数字对位是回采最大的坑**：后台页面上数字和标签的顺序不固定。三条策略按平台选：
    - `label_map`：中文标签行 + 下一行数值（抖音）
    - `number_order`：时间行之后按顺序取数字（小红书）
    - `number_patterns`：正则兜底
    新平台先用 `scripts/debug_selectors.py` 把页面结构打出来，再定策略。
15. 抓到全 0 不一定是失败——新发布的内容本来指标就是 0。要区分"抓取失败"和"数据为零"：看标题/封面有没有抓到。

## 生成质量

16. **不许编第一人称数据**（见 README 的防编数字一节）。这是产品红线，不是建议。
17. **审稿模型的 `pass` 字段不能信**：实测它会一边给 10/12 一边写 `pass:false`（把"建议改"当"不能发"）。判定必须用可复现规则：总分 ≥ pass_score **且**无 0 分项。
18. 连载封面：长标题塞不进集数时，模板引擎会把集数标记挪到正文首行——排版断言要检查这个。
19. 署名只认 `accounts[].handle`，留空就不渲染。**不要拿 `account` 键名（如 main）当昵称显示**，早期版本这么干，图上出现 `@main 同步号`。

## Windows / 工具链

20. **PowerShell here-string `@'...'@` 在工具包装层里会被吞掉结束符**，写文件改用文件写入工具，不要用 here-string。
21. **内联 `python -c "..."` 的双引号会被吃转义**导致 SyntaxError。跨两步以上的逻辑一律落成脚本文件再跑。
22. `Get-ScheduledTask -Filter` 在部分 pwsh 版本不可用，用 `-TaskName 'MediaForge*'`。
23. 跑 CLI 必须用虚拟环境的 python：`.\.venv\Scripts\python.exe -m app.cli <子命令>`。直接 `python app\cli.py` 会 ImportError（相对导入）。
24. **`db.exec_sql` 返回 lastrowid，UPDATE 拿不到影响行数**——状态流转要先查后改，别信 UPDATE 的返回值。
