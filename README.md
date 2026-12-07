# 联横充电桩查看

微信里点开就能看到 7 个充电桩的空闲插座数量。

```
https://vhuuyt.github.io/charger-status/
```

## 数据流

```
CloudBase 定时触发器（每 3 分钟）
    │  调 washpayer 接口（腾讯云国内出口，实测可通）
    ▼
云函数 washstatus
    │  写 status.json 并 commit 到 GitHub
    ▼
GitHub Pages 自动发布
    │  用户在微信里点开
    ▼
看到 7 个桩的空闲插座数
```

## 为什么是这个组合

平台接口 `https://www.washpayer.com/user/device/refreshPortStatus?logicalCode=<G...>`
**按 IP 段拦截数据中心出口**——实测：

| 出口 | 结果 |
|---|---|
| 你的电脑（中国 IP） | ✅ 200 |
| Cloudflare Workers（LAX/FRA） | ❌ 405 |
| GitHub Actions（美国 runner） | ❌ 405（7/7 全失败） |
| **腾讯云 CloudBase** | ✅ 200（7/7 成功） |

所以：**GitHub 负责托管和发布，CloudBase 负责取数**。两边各用其长。

## 目录结构

```
charging-stations/
├── index.html                    静态页面（站名与原版一致）
├── status.json                   数据快照（云函数自动更新）
├── cloudfunction/
│   ├── index.js                  云函数源码
│   └── washstatus/index.js       部署用（CLI 要求此目录结构）
├── update_status.py              本地抓取脚本（备用）
├── server.py                     本地调试服务
├── auto_update.py                本地抓取 + 推送（备用方案）
├── install_task.ps1              Windows 计划任务（备用方案）
├── update_task.cmd
├── tools/                        抓登录态工具（私密，不入库）
│   ├── mitm.py  run.py  verify.py  token.txt  certs/
├── .gitignore
└── README.md
```

## 部署配置（已完成）

| 项 | 值 |
|---|---|
| CloudBase 环境 | `charger-status-d3g8ry8ihce6d5477`（体验版，ap-shanghai） |
| 云函数 | `washstatus`（Nodejs24.11，1024MB，超时 30 秒） |
| GitHub 仓库 | `vhuuyt/charger-status`（Pages 已开启） |

**还差一步**：在 CloudBase 控制台建定时触发器（CLI 的触发器 API 在这个环境上不通，需手动建一次）。

### 建定时触发器

1. <https://console.cloud.tencent.com/tcb/env/chSCUbd> → 云函数 → `washstatus` → **触发器管理**
2. 点「新建触发器」
3. 填：

   | 项 | 值 |
   |---|---|
   | 触发器类型 | **定时触发器** |
   | 触发器名称 | `every3min` |
   | 触发周期 | **自定义** |
   | Cron 表达式 | `0 */3 * * * *`（7 位：秒 分 时 日 月 周，即每 3 分钟） |

4. 保存

之后就是全自动：每 3 分钟抓一次 → commit → Pages 自动发布。

### 验证

```bash
tcb fn invoke washstatus -e charger-status-d3g8ry8ihce6d5477 --params '{}'
```

返回里 `github` 字段显示 `{"ok":true,"commit":"xxxxxxx"}` 就说明链路通了。

也可以直接看仓库提交记录有没有「chore: 更新充电桩空闲状态」。

## 环境变量

云函数 `washstatus` 已配置：

| 变量 | 说明 |
|---|---|
| `WASHPAYER_TOKEN` | 登录态（JWT，30 天有效） |
| `GITHUB_TOKEN` | GitHub 访问令牌，需对该仓库 `contents:write` |
| `GITHUB_REPO` | `vhuuyt/charger-status` |
| `GITHUB_BRANCH` | `main` |

> ⚠️ `GITHUB_TOKEN` 当前用的是 `gh auth token` 的 OAuth 令牌，权限偏大。
> 建议换成最小权限的 fine-grained PAT：
> <https://github.com/settings/personal-access-tokens/new> →
> Repository access 只选 `charger-status` → Permissions → Contents: Read and write。

## 云函数行为

- 7 个桩**并发**抓取，约 1.5~2 秒
- 缓存 150 秒，避免同分钟重复抓
- **端口状态没变化就不提交**，避免每 3 分钟刷一堆 commit
- 全部失败时**不提交**，保留仓库里的旧数据
- 响应带 `Access-Control-Allow-Origin: *`

## 重新抓登录态（约 30 天一次）

```bash
cd tools
python run.py
```

按屏幕提示：设系统代理 → 在**电脑版微信**里打开 `https://www.washpayer.com/userLogin?l=G383693`
→ 授权完成跳到充电桩页面 → **关掉系统代理** → 回到窗口看结果。

拿到新 JWT 后更新两处：
1. CloudBase 云函数环境变量 `WASHPAYER_TOKEN`
2. 本地 `tools/token.txt`（备用方案用）

## 本地调试

```bash
python server.py --port 8800
# http://127.0.0.1:8800/
```

页面 + API 同源，`?refresh=1` 可强制跳过后端缓存重抓。

## 备用方案：不用 CloudBase

若不想用 CloudBase，可在本机跑（国内 IP 也能通）：

```powershell
powershell -ExecutionPolicy Bypass -File .\install_task.ps1
```

Windows 计划任务每 3 分钟跑 `auto_update.py`（抓取 + push），效果一样。
缺点是电脑关机就停更。

## 端口状态含义

| 原始值 | 含义 | 归类 |
|---|---|---|
| `idle` / `0` | 空闲 | 可充 |
| `busy` `working` `connected` `wait_disconnect` `finished` / `1` `5` | 占用 | 占用 |
| `fault` `forbidden` `ban` `estop` / `2` `3` | 故障、禁用 | 不可用 |

## 7 个桩

| 页面站名 | logicalCode | 设备号 |
|---|---|---|
| 东南校区工训楼-左 | `G383693` | 868739055110856 |
| 东南校区工训楼-中 | `G6107746` | 868327078407358 |
| 东南校区工训楼-右 | `G6107747` | 868327078501580 |
| 南食堂南侧-左 | `G6291260` | 869018081960819 |
| 南食堂南侧-右 | `G601485` | 861714054676519 |
| 生态楼-左 | `G443463` | 861714051972234 |
| 生态楼-右 | `G443452` | 861714051941643 |

全部属于同一平台 `p=6406db7c003048c134dea118`，一个登录态即可覆盖。

## 合规

只读取「哪个端口空着」这类用户端本来就能看到的公开信息，不采集其他用户数据、
不调用运营商后台接口、不做任何设备控制。请遵守对方服务条款。
