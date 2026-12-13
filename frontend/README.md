# GeoPilot D1 工作台

版本：V1.1

日期：2026-12-13

Vue 3 + TypeScript + Vite。后端启动方法见 `../backend/README.md`。

## 本地启动

Node.js 24，在 `frontend/` 执行：

```bash
npm ci
npm run dev
```

浏览器打开 `http://127.0.0.1:5173`。Vite 将 `/api` 和 `/_AMapService` 转发到 `http://127.0.0.1:8000`，保留 Host 便于后端同源检查。不要绕过代理改成跨域直连。

```bash
npm test
npm run typecheck
npm run build
npm audit --audit-level=moderate
```

构建产物在忽略的 `dist/`。本地开发联调使用 `npm run dev`；生产构建需要另配同源静态服务与这两个代理路径，D1 未交付公网部署。不把 `vite preview` 当生产服务器。

## 地图与页面

- 不设置任何 VITE_* 密钥，也不从构建环境读取 Key。运行时仅读取后端公开 JS Key 和安全代理路径；安全密钥由服务端附加。
- 地图底图来自高德 JS API 2.0；4 个班组起点、14/16 个工单均为自建模拟，虚线为示意连接，绝非导航路径。保留高德版权与 Logo。
- 点击地图 Marker 或左侧条目，在右侧查看技能、归属、时间窗与锁定状态。切换场景时清理旧覆盖物并重新适配视野，组件销毁时销毁地图。
- 缺 Key、后端不可达、SDK 加载失败和超时都有显式提示与重试；地图失败不影响左侧列表。配置失败不会显示假地图。
- 事件输入、三策略、千舆按钮均禁用并标记待接入；底部抽屉仅显示原排程与模拟来源，不声称完成了候选验证。

`@amap/amap-jsapi-loader@1.0.1` 实现了 reset()，但其官方类型未声明；`src/amap-loader.d.ts` 仅补齐该真实方法。组件测试用 stub SDK，不证明真实地图渲染通过。

Mac 验收步骤及实际脱敏结果见 `../docs/P2_D1_DELIVERY.md`。`test-results/` 保留本次自测日志，`package-lock.json` 固定依赖；node_modules/dist 不入 Git。

## 修订记录

| 版本 | 日期 | 变更 |
|---|---|---|
| V1.1 | 2026-12-13 | D1 工作台、地图联调、失败路径、测试与安全说明 |
