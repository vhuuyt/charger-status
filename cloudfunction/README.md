# CloudBase 部署配置（不含密钥）
#
# 实际部署用 cloudbaserc.json（本地文件，含密钥，已被 .gitignore 排除）
#
# 部署命令：
#   tcb deploy -e charger-status-d3g8ry8ihce6d5477
#
# 注意：CLI 要求函数代码放在 <functionRoot>/<函数名>/ 目录下，
#       所以 cloudfunction/washstatus/index.js 是真正的部署入口，
#       cloudfunction/index.js 是同一份源码的副本（便于本地直接 require 测试）。
#
# 定时触发器需在控制台手动创建（CLI 的触发器 API 在体验版环境上不通）：
#   云函数 washstatus → 触发器管理 → 新建
#     类型：定时触发器
#     名称：every3min
#     Cron：0 */3 * * * *
#
# 环境变量（在控制台配置，或写进本地 cloudbaserc.json）：
#   WASHPAYER_TOKEN  登录态 JWT（30 天有效）
#   GITHUB_TOKEN     GitHub 令牌（该仓库 contents:write）
#   GITHUB_REPO      vhuuyt/charger-status
#   GITHUB_BRANCH    main
