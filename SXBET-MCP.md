# SXBet Sports MCP 使用手册

通过 `backend.agent_tools`（stdio MCP）以只读方式查询 SXBet Sports 的赛事、钱包余额、时段剩额，并试算 USDC 串关金额。

## 安装与注册

```powershell
git clone https://github.com/majunwuxi/sxbet_sports.git C:\Tools\sxbet_sports
cd C:\Tools\sxbet_sports
uv sync --locked --extra agent

[Environment]::SetEnvironmentVariable('SXBET_BASE_URL','https://你的实际域名','User')
[Environment]::SetEnvironmentVariable('SXBET_AGENT_READ_TOKEN','与 VPS 相同的只读令牌（>=32字符）','User')

codex mcp add sxbet-sports -- uv --directory C:\Tools\sxbet_sports run --locked --extra agent python -m backend.agent_tools
```

## 可用工具

- `project_wallets`：查询已配置 SX Bet 钱包
- `project_wallet_budget`：查询钱包 USDC 余额与当前时段剩余额度
- `project_games`：查询足球 / NBA 赛程
- `parlay_stake`：按余额比例与剩额试算建议 USDC 本金
