# `sxbet-api.service` 重启策略说明

- **适用范围**：SXBet Sports 生产环境（Ubuntu 24.04 / systemd 255）
- **涉及单元**：`sxbet-api.service`
- **配置文件**：`/etc/systemd/system/sxbet-api.service.d/restart-always.conf`

---

## 一、为什么需要这份配置

网站前端静态页面由 Nginx 直接托管，后端 API 是独立进程，监听 `127.0.0.1:8000`。一旦 API 进程退出，首页仍然返回 `200`，但所有 `/api/*` 请求都会失败——用户侧表现为页面能打开、登录转圈、或完全白屏。

原始单元文件的策略是：

```ini
Restart=on-failure
RestartSec=5
```

它足以覆盖大部分崩溃场景，但进程以退出码 `0` 正常退出时，systemd 视为“任务已完成”，不再拉起。对常驻服务而言，非预期的自行终止（依赖库触发 `sys.exit(0)`、内部优雅关闭逻辑被误触发等）同样需要自动重启。

---

## 二、drop-in 配置内容

- **文件路径**：`/etc/systemd/system/sxbet-api.service.d/restart-always.conf`
- **权限**：`0644`，所有者 `root:root`

```ini
[Unit]
# 60 秒窗口内，启动次数达到 10 次即停止重试并置为 failed
StartLimitIntervalSec=60
StartLimitBurst=10

[Service]
Restart=always
```

> **版本注意**：在 systemd 255（Ubuntu 24.04）中，`StartLimitIntervalSec` 与 `StartLimitBurst` 必须写在 `[Unit]` 段；若误写在 `[Service]` 段会被忽略并产生 `Unknown key` 告警。

---

## 三、运维操作

### 创建 / 重建

```bash
sudo install -d -m 0755 /etc/systemd/system/sxbet-api.service.d
sudo tee /etc/systemd/system/sxbet-api.service.d/restart-always.conf > /dev/null <<'EOF'
[Unit]
StartLimitIntervalSec=60
StartLimitBurst=10

[Service]
Restart=always
EOF
sudo chmod 0644 /etc/systemd/system/sxbet-api.service.d/restart-always.conf
sudo systemctl daemon-reload
```

### 验证

```bash
systemctl show sxbet-api -p Restart -p RestartUSec -p StartLimitBurst
systemctl show sxbet-api -p DropInPaths
```

### 触发 `start-limit-hit` 后的手工恢复

```bash
sudo systemctl reset-failed sxbet-api.service
sudo systemctl start sxbet-api.service
```

### 回滚

```bash
sudo rm /etc/systemd/system/sxbet-api.service.d/restart-always.conf
sudo systemctl daemon-reload
```

---

## 四、与其他防护机制及依赖链的关系

| 层 | 机制 | 覆盖场景 | 恢复时间 |
|---|---|---|---|
| 1. systemd | `Restart=always` + `RestartSec=5` | 进程崩溃、OOM、信号杀死、退出码 `0` 非预期自退 | 约 5～9 秒 |
| 2. 看门狗 | `sxbet-watchdog.timer`，每分钟探 `health/live`，失败则 `start` | 服务被人为 `stop`、systemd 重试超限放弃、或偶发未启动 | 常规 ≤ 60 秒 |
| 3. 部署脚本 | `deploy/scripts/deploy.sh`，构建前置 + 原子切换 + `restart` + 失败回滚 | 发版导致的停服窗口与坏产物上线 | 停服窗口约数秒 |

- **部署锁**：看门狗在检测到 `/run/lock/sxbet-deploy.lock` 时会主动让路，避免打断发版。
- **迁移依赖**：`sxbet-api.service` 与 `sxbet-migrate.service` 通过 `Wants=`/`After=` 关联，发版脚本会先执行迁移并校验 `Result=success` 后再重启 Worker 和 API。
- **无单进程咨询锁限制**：SXBet Sports 已移除原 PolySports 的内存态 Combo RFQ 单进程咨询锁（报价与状态持久化在 PostgreSQL 中）。
- **`sxbet-worker.service`**：Worker 默认保持 `Restart=on-failure` + `RestartSec=5`，并由看门狗兜底。
