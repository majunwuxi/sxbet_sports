# SXBet Sports

SXBet Sports 是一个面向个人自托管的 **SX Bet (OBv3) 体育赛事（足球 & NBA）交易与复盘工作台**。  
基于 **SX Rollup (`chainId=4162`)** 与 **USDC** 结算，完整支持 **Maker 挂单 (`GTC`) + Taker 吃单 (`IOC` / `FOK`)**、**串关 (`Parlay RFQ`)**、**Centrifugo 实时盘口 WebSocket**、**外部赛果核验（API-Football / ESPN / BallDontLie）** 以及 **每日盈亏日历与导出**。

---

## 核心功能

- **SX Bet OBv3 市场发现**：自动拉取 `GET /markets/active`（足球 `sportId=5`、NBA `sportId=1, leagueId=1`），过滤冠军盘与半场盘口，保留全场 `1x2`、`moneyline`、`spreads`、`totals`、`dnb`。
- **精确赔率与 EIP-712 签名**：使用 `Decimal` 高精度计算 `percentageOdds`（$10^{20}$）、隐含概率与十进制赔率，按 `oddsLadderStepSize`（默认 `125`）向下取整，严格遵循 OBv3 8 字段 `Order` 结构体签名。
- **Maker / Taker 双模式**：单场下单支持 Taker 吃单（`IOC`/`FOK`）与 Maker 挂单（`GTC`），并支持未成交挂单一键撤单（`DELETE /orders-v3`）。
- **串关交易（Parlay RFQ）**：支持选腿保存草稿、绑定 SX Bet 60 秒临时串关 `marketHash` 读取报价并签名提交（`SXBET_PARLAY_EXECUTION_ENABLED=true` 时启用实盘）。
- **安全架构**：
  - 单管理员 Cookie 会话（`__Host-sxbet_session` / `__Host-sxbet_login`），`Origin` + `X-CSRF-Token` 双校验与登录限流。
  - 后端代理签发 Centrifugo 短效 WebSocket token（`/api/v1/ws-token`），前端不接触 `x-sx-api-key`。
  - SMTP 密码使用标准 `cryptography.fernet.Fernet` AEAD 加密存储（已替换原自研流密码）。
  - Nginx CSP 已放行 `wss://realtime.sx.bet` 与 `wss://realtime.toronto.sx.bet`。

---

## 本地开发运行

```bash
# 1. 安装依赖
uv sync --locked --group dev
cd frontend && npm ci && cd ..

# 2. 交互式生成并校验环境变量（推荐；私钥与 API Key 不回显，也可手动复制 .env.example）
uv run --locked python -m backend.init_env --output .env

# 3. 执行干净的 SX Bet 数据库迁移并初始化管理员
uv run --locked alembic upgrade head
uv run --locked python -m backend.init_admin --username admin

# 4. 启动 API、Worker 与前端
uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8000
uv run --locked python -m backend.worker
cd frontend && npm run dev
```

同步未来 36 小时赛程：

```bash
uv run --locked python -m backend.sync_cli football
uv run --locked python -m backend.sync_cli nba
```

---

## 测试与构建

```bash
uv run --locked ruff check backend tests
uv run --locked pytest -q
cd frontend
npm test
npm run build
```

---

## 仓库同步

- 同步仓库：`https://github.com/majunwuxi/sxbet_sports`
- 部署说明见 [DEPLOY.md](DEPLOY.md)，MCP 只读工具见 [SXBET-MCP.md](SXBET-MCP.md)。
