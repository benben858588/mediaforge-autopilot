# MediaForge — 自媒体全自动流水线（Agent Skill）

给方向和主题，**选题 → 连载 → 文案 → 图集 → 审稿 → 发布 → 数据回采 → 调权** 全自动闭环跑。
人只出现在两个地方：扫码登录授权、偶尔看一眼被闸门拦下的稿子。

这是一个 **Agent Skill**：把本目录放进 agent 的技能目录（`.user_skills/` 或等价位置），
对 agent 说"帮我搭一套自动发布抖音/小红书的流水线"，它会自己读本技能、执行 `scripts/bootstrap.ps1`、
把项目落到你指定的目录。

---

**直接下载（不用 clone）**：[Releases v1.0](https://github.com/benben858588/mediaforge-autopilot/releases/tag/v1.0)
→ 取附件 `mediaforge-autopilot-v1.0.zip`，解压后得到 `mediaforge-autopilot/` 目录，整个放进技能目录即可，无需手动改名。

## 你会得到什么

| 环节 | 做法 |
|---|---|
| 选题 | 主题线（连载）+ 散点种子，按策略臂加权采样，14 天去重 |
| 连载 | 封面标 `系列名 之N/总集数`，正文承接库里上一篇真实标题，结尾预告下一集真实主题 |
| 文案 | 写作模型出稿，另一条便宜模型链按 6 项打分把关，不过线带意见重写，再不过不自动发 |
| 图集 | 本地排版引擎渲染竖版卡片（不用生图模型：省额度、不换脸、字号可控） |
| 发布 | 复用开源项目 [social-auto-upload](https://github.com/dreammis/social-auto-upload)，登录态 + 浏览器自动化 |
| 回采 | 抓创作者后台，三条数字对位策略适配不同平台排版 |
| 进化 | 多臂老虎机按真实数据调六类权重（角度/标题/封面/时段/系列线/写稿模型） |

## 30 分钟跑通

```powershell
# 一条命令：复制骨架 + 建 venv + 装发布器 + 体检
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1 -Target D:\work\mediaforge
```

然后按提示做三件只有人能做的事：填模型 key、改赛道与连载线、扫码登录。
最后先 `cycle --dry` 演练，满意了再把 `pacing.dry_run` 改成 `false`。

日常只剩三条命令：`stock`（备货）、`review`（看待人工稿）、`report`（今天发了啥）。
挂上计划任务后，每天自己转：早上补库存，四个黄金时段投放，深夜回采 + 调权。

## 已验证 / 未验证

- **已真机跑通**：抖音图文、小红书图文发布，加后台数据回采
- **未验证**：YouTube / X / TikTok / Google / 视频号 / B站 —— 架构留了接口，别直接 enable
- 国内平台**没有官方个人发布 API**，这套走登录态自动化，**有账号风控风险**：
  默认限频 3 条/天、同账号间隔 90 分钟，且必须真人扫码授权。请自行评估并承担相应风险。

## 使用前必读的两条硬约束

- **不许编第一人称实测数据**。系统会把"已发布条数 / 库存条数 / 回采均值"注入提示词，
  只有这份数据里的数字才许直接引用。这是产品红线，不是建议——编出来的"我用了一个月"评论区一问就穿帮。
- **AI 生成内容按平台要求显式标识**；真人形象、明星脸、医疗效果、功效宣称不能用生成内容承载。

## Windows 部署必看

**所有 `.ps1` 必须是 UTF-8 with BOM。** 计划任务用系统自带的 `powershell.exe`（5.1），
它按 ANSI/GBK 读无 BOM 的 UTF-8，中文注释会变乱码并吞掉引号，表现为"任务返回 1、日志一个字节都没写"。
校验（别用 pwsh 验，验不出来）：

```powershell
$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("脚本路径",[ref]$null,[ref]$e); $e.Count  # 必须 0
```

## 目录

```
SKILL.md                        agent 读的操作手册（边界、部署、命令、排障、红线）
scripts/bootstrap.ps1           一条命令落地新项目
scripts/secret_scan.py          打包/分享前的脱敏自检（带 --selftest）
references/platform-pitfalls.md 24 条实测坑（登录、模型、回采、Windows 工具链）
references/desensitize-checklist.md  脱敏清单
assets/mediaforge-template/     干净项目骨架（app 代码 + 配置模板 + 部署脚本 + 架构文档）
```

## 凭据处理

本仓库不含任何凭据。`.env`、平台登录态 `cookies/*.json`、数据库、运行产物与日志都不入库，
`bootstrap.ps1` 只生成 `.env.example` 空模板。想再确认一遍：

```bash
python scripts/secret_scan.py --selftest      # 先确认扫描器本身没写坏
python scripts/secret_scan.py . --strict      # 再扫包，退出码必须为 0
```

## License

未附许可证文件，默认保留所有权利。需要 MIT 或其他协议请提 issue。
