# Security Policy

## 安全设计原则

- **零公网默认暴露**：建议仅在家庭局域网或通过 Tailscale / WireGuard 等私有组网访问，切勿将 `8091` / `5244` / `8080` 直接暴露到公网。
- **凭据最小权限**：所有配置文件（`data/config.json`、`pansou.env`、`data/notifications.json`、网盘 Cookie）均以 `0600` 权限落盘，绝不回传给浏览器前端，且全部纳入 `.gitignore`。
- **非 root 容器运行**：Docker 镜像默认通过 `su-exec` 降权为非 root 用户运行。
- **严格边界防护**：
  - 严格的 `Content-Security-Policy`（`script-src 'self'`）与 CSRF 校验；
  - 所有文件写入与字幕/播放路径均做目录穿越拦截与白名单校验；
  - AI MCP 接口默认关闭，需用户主动生成 Bearer 令牌后启用，且不提供任何自动下载或删除文件工具；
  - 网盘自动清理功能默认关闭，开启后仅清理本次分享临时转存文件，绝不删除个人网盘既有文件。

## 报告安全漏洞

如发现潜在安全漏洞，请勿在公开 Issue 中直接披露敏感细节或利用脚本，可通过 GitHub Security Advisories 私密报告，我们将尽快核实并修复。
