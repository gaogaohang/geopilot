# 域策 GeoPilot · 本地与公网部署指南

## 1. 部署前安全核对清单（必读）

1. **所有密钥仅留服务端 `.env`**，严禁将 `.env` 提交至 Git 或打包进前端镜像。
   - `AMAP_JS_KEY`（公开 JS Key）须在高德控制台配置**域名白名单**；
   - `AMAP_JS_SECRET` 永不下发浏览器，由后端 `/_AMapService` 同源安全代理注入；
   - `AMAP_WEB_KEY`、`QIANYU_API_KEY`、`LLM_API_KEY` 仅后端进程持有。
2. **单 Worker 运行约定**：后端强制使用 `--workers 1`，确保同一 `AMAP_WEB_KEY` 共享进程内 `≤ 2 QPS` 硬限速器、300s 内存路网缓存与高德千舆同会话 0 积分去重池。
3. **公网防刷保护**（已在 `.env.example` 提供）：
   - `GEOPILOT_ISOCHRONE_MAX_NEW_CALLS=12`：限制单实例最多产生 12 次新千舆等时圈计费任务（≤ 3,000 积分），保护参赛积分不被刷爆；已查询参数仍可 0 积分复用。
   - `GEOPILOT_PARSE_MAX_NEW_CALLS=60`：限制单实例最多真实调用 60 次新自然语言大模型解析，配合同文本 1 小时内存 0 成本缓存（预设示例按钮重复点击零消耗），锁死公网大模型账单上限。
   - `GEOPILOT_PARSE_RATE_LIMIT_PER_MIN=15`：限制单 IP 自然语言解析频率。
   - `GEOPILOT_DEMO_TOKEN`（可选）：本地留空免鉴权；公网暴露时如需保护外部付费接口，可配置口令（或在反代层启用 HTTP Basic Auth），未携带口令时仍可畅玩离线合成模式。

---

## 2. Docker Compose 一键部署（本地 OrbStack / 腾讯云 CVM 通用）

### 第一步：准备 `.env`
```bash
cp .env.example .env
# 用编辑器填入 AMAP_WEB_KEY / AMAP_JS_KEY / AMAP_JS_SECRET / LLM_* / QIANYU_API_KEY
```

### 第二步：构建并启动
```bash
docker compose up -d --build
```
- 默认监听 `http://<服务器IP>:8080`（可通过 `GEOPILOT_PORT=80` 改端口）。
- 验证健康状态：
  ```bash
  curl -s http://127.0.0.1:8080/api/health
  ```
- 查看脱敏日志（后端已启用 `--no-access-log` 与密钥过滤器）：
  ```bash
  docker compose logs -f --tail=50
  ```

### 第三步：公网 HTTPS 反代建议（腾讯云 / 域名上线）
在云服务器宿主机配置 Nginx / Caddy 申请 HTTPS 证书并反代至 `http://127.0.0.1:8080`，务必透传原始 `Host` 头（确保 `/_AMapService` 同源校验与高德 JS API 域名白名单一致）：
```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 180s;
}
```
随后登录高德开放平台控制台，将正式公网域名加入 `AMAP_JS_KEY` 白名单即可。
