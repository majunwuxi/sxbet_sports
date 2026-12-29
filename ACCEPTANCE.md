# SXBet Sports 最终验收记录

验收日期：2026-12-29。范围为独立 **SXBet Sports (OBv3)** 应用；以下交易及赛事上游均使用模拟数据或公开只读元数据验证，未发送真实资金订单。

## 已执行

- **后端静态检查**：`uv run --locked ruff check backend tests` → 全部通过（`All checks passed!`）。
- **后端单元测试**：`uv run --locked pytest -q` → 76 项全部通过（覆盖 EIP-712 8 字段签名往返、阶梯赔率取整、足球/NBA 市场过滤、Maker/Taker 下单校验、预览令牌、风控时段窗口、Adapter 下单/撤单、胜/负/走盘/无效盈亏与赛果核验、Fernet SMTP 加密、日志脱敏等）。
- **前端单元测试**：`cd frontend && npm test` → 4 个测试文件 / 14 项全部通过（含 `comboDraft` 与 `subscribeSxBook` Centrifugo WS 握手、心跳与盘口解析）。
- **前端类型检查与生产构建**：`cd frontend && npm run build`（`vue-tsc --noEmit && vite build`）→ 构建通过。
- **SX Bet 公开元数据核验**：已从目标 VPS 实测 `GET https://api.sx.bet/metadata/obv3`，返回 `"status": "success"`、`chainId: 4162`、`OBv3 Escrow` 与 `USDC` 配置一致。

## 仍需在目标环境核验

- 目标 VPS 出口 IP 所属国家/地区核验，以及带真实 `x-sx-api-key` 访问 `GET /user/realtime-token-v3/api-key` 等鉴权接口不会触发地区限制（403/451）。
- 真实 SX Rollup (`chainId=4162`) 钱包私钥、USDC 余额、OBv3 Escrow 授权、实盘 Maker/Taker 下单、撤单及串关（Parlay RFQ）成交。
- API-Football / BallDontLie 真实密钥（如需使用）及赛果绑定核验；足球赛果默认支持 ESPN 无密钥查询。
- 正式 PostgreSQL 空库迁移（`alembic upgrade head`）、管理员初始化、Nginx HTTPS（`deploy/nginx/sxbet.conf`）、systemd 服务安装与备份恢复演练，步骤见 [DEPLOY.md](DEPLOY.md)。
