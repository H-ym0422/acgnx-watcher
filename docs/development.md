# 开发与部署

## Telegram 集成

`outbox.py` 根据资源收据或来源识别资源通知，在发送和重试时读取 `resources_feishu_only`。`notifications.py` 仅对这些消息限定飞书渠道并跳过镜像，不关闭 `HYM_SYNC`。`coverage.py` 对照逐集基线和成功收据；队列复核只看成功收据，避免把等待重试当成送达。

三个通知工作流使用 id-token 写权限申请短期 OIDC 令牌。机器人验证签名、受众、仓库 ID、分支和工作流路径。只有 watch 可以领取和回执私聊任务。Bot Token 与模型密钥保留在 Cloudflare，仓库无需配置。使用模拟凭据运行测试。

## 本地验证

运行程序只依赖 Python 标准库；建议 Python 3.12。开发检查额外需要 PyYAML、Bash；Actions JS 参数链测试需要 Node.js。

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python check_workflows.py --require-bash
```

测试使用固定 RSS 和模拟的接口返回，不发送真实通知。CI 使用 Linux 检查工作流 YAML/Bash 和全部回归测试。

## 模块

history.py 复用所有者校验和已确认的私聊任务。补发直接调用飞书，不写自动推送收据。rss_search.py 只访问固定补充站点；parsing.py 读取 Nyaa 的 infoHash、蜜柑详情页哈希和 AniBT 的 torrent/infohash，按站点与关键词复用请求，合并后沿用原有规则。测试见 tests/test_history_sites.py。

| 文件 | 职责 |
|---|---|
| acgnx_watch.py | 命令入口、采集编排、版本筛选、队列执行与一轮调度 |
| add_rule.py | 搜索向导、回溯、清单与命令行规则管理 |
| issue_commands.py | Issue 权限、兼容命令、原清单快照和执行结果 |
| watcher_core/natural_language.py | 常见中文操作及番名、季度、集数、组名提取 |
| watcher_core/issue_natural.py | 条件冲突校验、唯一规则选择及兼容路由 |
| watcher_core/resource_query.py | 仅读取采集，按季度/集数/字幕组回复资源 |
| watcher_core/network.py | HTTP 与镜像探测 |
| watcher_core/parsing.py | RSS、集数、字幕、季号、组名解析 |
| watcher_core/matching.py | 规则匹配、普通兜底抑制 |
| watcher_core/broadcast_news.py | 官网资讯发现、公告缓存、延期保护和播出变更通知 |
| watcher_core/finale_evidence.py | 同站活动、日期及蓝光目录交叉核对，仅用于首发 |
| watcher_core/profiles.py | 复用分季条目、独立核验 Bangumi、AniList 和 AniBT，保留查询诊断与检查间隔。测试见 tests/test_profiles.py |
| watcher_core/finale.py | 区分最终集号与播完状态、Bangumi 正片目录核验、人工出处与最终话跨组去重 |
| watcher_core/season_status.py | 官方最终集与播完证据、完结标记和补档分类 |
| watcher_core/sequel.py | 官网续季识别、一次性通知及所有者确认加追 |
| watcher_core/group_policy.py | 续季 21 天兜底、公开停做声明与恢复原组确认 |
| watcher_core/fallback_wait.py | 按订阅和集号计时、候选保存与指定组优先 |
| watcher_core/notifications.py | 飞书等渠道与响应判断 |
| watcher_core/configuration.py | 字段验证与原子配置写入 |
| watcher_core/rules.py | 稳定 ID、重复规则检查、保留 ID 的修改 |
| watcher_core/state_store.py | 状态版本、备份恢复与旧键兼容 |
| watcher_core/health.py | 全局与单部番源可用性、故障／恢复转移 |
| watcher_core/release_identity.py | 资源类型、编号证据、范围覆盖及旧键兼容 |
| watcher_core/outbox_policy.py | 发送前按当前规则重新验证，季度不明时暂缓 |
| watcher_core/remote_checkpoint.py | Actions main 的远端队列／收据检查点 |
| watcher_core/send_budget.py | 重试与新通知共享发送数量和时间预算 |
| watcher_core/rss_search.py | 新旧关键词 RSS 入口、镜像切换和响应有效性校验 |
| watcher_core/collection.py | 双路抓取、逐规则源统计和季度证据 |
| watcher_core/cycle.py | 一轮采集、筛选、等待和队列调度 |
| watcher_core/outbox.py | 持久队列发送及逐条收据 |
| watcher_core/presentation.py | 推送文案 |
| watcher_core/discovery.py | 搜索、选组清单与规则构建 |
| watcher_core/backfill.py | 初始化基线、回溯范围与历史通知 |
| watcher_core/watchlist.py | 规则、源状态、待确认季度和送达记录展示 |
| watcher_core/rule_cli.py | 加番／修改／暂停等命令编排 |

主入口保留兼容函数，集中提供运行依赖；功能模块各自负责采集、队列、展示或命令编排。测试同时覆盖模块规则和真实入口组合，不依赖真实推送接口。故障测试包括大队列分批、远端失败时禁止发送、规则修改后的旧队列、别名／合集覆盖、漫画缓存清理、单部番告警与季度待确认。

## 云端部署

已有仓库升级：合并通过 CI 的 PR，保留 config.json/state.json，让下一轮工作流完成状态迁移和备份。仅修改监听程序时无需重新部署 Worker；修改 cloudflare-cron 中的定时器逻辑时，要更新现有 Worker 并保留 Secrets、变量和定时配置。连续失败状态使用 SCHEDULER_HEALTH KV 绑定。

新部署：复制项目到自己的仓库，将 config.example.json 复制为 config.json 并调整规则。
在仓库 Actions Secrets 配置 `ACGNX_WEBHOOK_URL`（飞书群机器人），加签时补 `ACGNX_FEISHU_SECRET`。
其他渠道沿用代码中的对应 Secrets。密钥不得放入公开配置。先手动运行 watch.yml 的测试模式验证通知，再配置 [Worker](../cloudflare-cron/README.md)。

三个写状态工作流共用并发组并检出 main。GitHub 并发组不保证先进先出，大量连续操作仍需检查运行结果。提交历史是恢复记录，不要随意压缩或删除状态提交。

## 贡献与发布

修改解析规则请附固定标题/RSS 样本和期望结果；修改工作流要同时验证生产端 JS 与消费端 Python。
功能改动与状态迁移需写清回滚限制。截图和示例不得包含 Webhook、Token 或其他密钥。

许可证尚未由项目所有者选择，公开可读不等于授权第三方再分发；准备正式开源时由所有者明确许可。

## 功能与文档同步

每次新增、移除或改动功能，应在同一个 PR 里检查 README、交付索引、使用说明、专题说明、故障恢复和变更记录。先沿用户操作顺序读一遍现有文档，重写受影响的小节、示例、默认值、术语和交叉链接，删除或替换已失效的做法。变更记录只概述差异并关联 PR，不能代替当前使用说明。

如果修改会影响通知、配置、状态迁移、恢复或模板生成，也应检查对应文档、配置示例或生成器。历史快照应标出日期和历史用途，不能用旧快照解释当前行为。PR 验证说明需记录改了哪些文档；确实不影响使用时，说明检查看过哪些入口及原因。维护要求见[仓库约定](../AGENTS.md)。

## Issue 清理认证与一次性维护

`issue-rule.yml` 在规则删除成功且状态保存成功后，使用 `ACGNX_ISSUE_DELETE_TOKEN` 创建独立的 Octokit 客户端执行 `deleteIssue`。不要仅覆盖默认客户端单次请求的 Authorization 请求头，其认证 hook 可能重新写入默认机器人身份。普通回复和归档继续使用默认机器人客户端，避免所有者评论再次触发 Issue 指令。

`cleanup-issues-20261019.yml` 是已完成的一次性维护：验证所有者身份、三条当前规则及每条目标的编号、节点 ID 和标题；只清理固定的 61 条历史 Issue，排除 PR 与后来新增的 Issue。它与状态写入任务共用并发组，不修改 config/state、不发送飞书通知；不要扩展为默认扫描删除所有 Issues。

追番记录 Issue 是整理时的入口，不替代 config.json 或自动生成的《我的番剧》。修改追番列表的固定说明需同时更新 `watcher_core/watchlist.py`，否则下次生成会覆盖手工文案。飞书应用发送支持不等于已实现撤回；当前没有自动撤回与界面自动化实现。

定时器回归测试运行 `node --test cloudflare-cron/scheduler-health.test.mjs`，CI 使用 Node.js 24。测试模拟 GitHub、飞书与 KV，覆盖单次失败、连续失败、近期运行复核、恢复、通知重试和密钥不落盘；不发送真实通知。当前生产 GH_TOKEN 使用经典式个人访问令牌，类型由运行时诊断确认。

## 播出资讯与资源去重

watcher_core/broadcast_news.py 使用标准库读取官网和 Bangumi，缓存按规则保存。支持公开 HTML 新闻和 newslist.json 适配；不执行外部脚本。客户端设有来源校验、响应大小和联网总时限，错误不阻断正常资源检查。

fallback_wait.py 与 outbox_policy.py 共用复播时间下界，普通检查、加番回溯和失败消息重试执行同一等待规则。release_identity.py 集中识别音乐等非动画资源。outbox.py 的送达收据保留 btih_history，发送前按规则隔离去重。tests/test_broadcast_news.py 覆盖真实标题、时区、旧缓存、官网发现、查询失败、停播范围及重复发送；测试不发送真实通知。

播出变更回归覆盖新增订阅发现官网及新闻页、未定复播、官方原因、北京时间转换、通知重试与持久去重、日程变化取消旧消息、RSS 故障时发送资讯提醒；特别篇覆盖 OVA／OAV／OAD 身份及与 TV 集号隔离。

周提醒回归包含：提前公告的一周停播只提醒一次、长停播每隔七天最多一次、错过的周不补发、失败不推进计时、兼容已有成功记录、日期变化仍限制频率、复播日停止、未知复播不提醒、发送前强制核对及陈旧／部分成功的资讯不能发送。

`tests/test_cour.py` 覆盖分割放送、季度官网定位、双组提醒和本地 Git 并发写入。完结和续季的回归测试分别位于 `tests/test_season_completion.py` 与 `tests/test_sequel_follow.py`，覆盖完结证据、归档特别篇分类、官宣去重、所有者确认、21 天等待、明确停做、原组资源暂存和确认后补发。续季规则通过 `sequel_parent` 区分；相关状态见[排障说明](recovery.md#官宣了却没收到续季消息)。
