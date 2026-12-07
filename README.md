# 联横充电桩查看

微信里点开就能看到 7 个充电桩的空闲插座数量。

```
https://vhuuyt.github.io/charger-status/
```

## 目录结构

```
charging-stations/
├── index.html                    静态页面（站名与原版一致）
├── status.json                   数据快照（定时任务更新）
├── update_status.py              抓取脚本 → 生成 status.json
├── server.py                     本地服务（页面 + API 同源，方便调试）
├── .github/workflows/
│   └── update-status.yml         定时任务（每 3 分钟）
├── tools/                        一次性工具：抓登录态（不上传 GitHub）
│   ├── mitm.py                  HTTPS 中间人代理
│   ├── run.py                   抓取入口
│   ├── verify.py                验证脚本
│   ├── token.txt                登录态（30 天有效，私密）
│   └── certs/                   本地 CA 证书（私密）
├── .gitignore
└── README.md
```

## 工作方式

```
定时任务（每 3 分钟）
    │  调 washpayer 接口
    ▼
status.json（只有空闲数，无任何凭证）
    │  commit 回仓库
    ▼
GitHub Pages 静态托管
    │  用户在微信里点开
    ▼
看到 7 个桩的空闲插座数
```

页面自身也会每 3 分钟自动拉一次，并提供「立即刷新」按钮。

## 数据源说明

平台接口 `https://www.washpayer.com/user/device/refreshPortStatus?logicalCode=<G...>`，
请求头需要 `platform: h5` + `jwt-token` + `jwt-auth-domain: MyUser`。

登录态来自微信 OAuth 静默授权（`scope=snsapi_base`），由 `tools/` 下的代理脚本抓取，
有效期 30 天。

**该平台按 IP 段拦截数据中心出口**——实测 Cloudflare Workers 出口会收到 405，
所以抓取任务必须跑在能正常访问的国内网络环境。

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

## 重新抓登录态（约 30 天一次）

```bash
cd tools
python run.py
```

按屏幕提示操作：设系统代理 → 在**电脑版微信**里打开 `https://www.washpayer.com/userLogin?l=G383693`
→ 微信授权完成、跳到充电桩页面 → **关掉系统代理** → 回到窗口看验证结果。

拿到新 token 后更新到定时任务的环境变量：

```
仓库 → Settings → Secrets and variables → Actions → New repository secret
Name: WASHPAYER_TOKEN
Value: <新的 JWT>
```

## 本地调试

```bash
python server.py --port 8800
# 打开 http://127.0.0.1:8800/
```

页面 + API 同源，`?refresh=1` 可强制跳过后端缓存重抓。

## 端口状态含义

| 原始值 | 含义 | 归类 |
|---|---|---|
| `idle` / `0` | 空闲 | 可充 |
| `busy` `working` `connected` `wait_disconnect` `finished` / `1` `5` | 占用 | 占用 |
| `fault` `forbidden` `ban` `estop` / `2` `3` | 故障、禁用 | 不可用 |

## 合规

只读取「哪个端口空着」这类用户端本来就能看到的公开信息，不采集其他用户数据、
不调用运营商后台接口、不做任何设备控制。请遵守对方服务条款。
