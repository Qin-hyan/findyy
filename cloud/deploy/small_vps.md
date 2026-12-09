# 小 VPS 部署准备（Findy Cloud）

> 目标：1 vCPU / 512MB–1GB RAM 的小型 VPS 也能跑 Findy Cloud API。
> **VPS 只跑云端元数据/日志服务，不跑 OWLv2/DINOv2/DeepSeek 模型。**

## 最低配置

| 项目 | 最低 | 建议 |
|---|---|---|
| vCPU | 1 | 1–2 |
| RAM | 512MB（加 1GB swap） | 1GB |
| 磁盘 | 5GB | 10GB |
| Python | 3.11+ | 3.12/3.13 |
| 对外端口 | 443（反代） | 仅 443，8780 只监听 127.0.0.1 |

估算：FastAPI + SQLite + 少量请求常驻约 60–120MB；pip 安装时峰值可能 >512MB，
建议先在本地构建虚拟环境或加 swap。

## 目录

```text
/opt/findy/
  cloud/
  .venv/
  data/cloud.sqlite
/etc/findy/cloud.env
```

## 环境变量（示例，不提交真实值）

```ini
CLOUD_DB_PATH=/opt/findy/data/cloud.sqlite
CLOUD_HOST=127.0.0.1
CLOUD_PORT=8780
CLOUD_PROVISIONING_KEY=<随机长串>
CLOUD_TOKEN_PEPPER=<随机长串>
```

## systemd

`/etc/systemd/system/findy-cloud.service`：

```ini
[Unit]
Description=Findy Cloud API
After=network.target

[Service]
User=findy
WorkingDirectory=/opt/findy
EnvironmentFile=/etc/findy/cloud.env
ExecStart=/opt/findy/.venv/bin/python -m cloud.server
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now findy-cloud
curl http://127.0.0.1:8780/api/v1/health
```

## 反向代理/TLS

Caddy（自动 HTTPS，推荐小 VPS）：

```caddy
findy.example.com {
    reverse_proxy 127.0.0.1:8780
}
```

Nginx 等价：

```nginx
server {
  listen 443 ssl http2;
  server_name findy.example.com;
  ssl_certificate     /etc/letsencrypt/live/findy.example.com/fullchain.pem;
  ssl_certificate_key /etc/letsencrypt/live/findy.example.com/privkey.pem;
  location / { proxy_pass http://127.0.0.1:8780; proxy_set_header Host $host; }
}
```

## 安全

- 防火墙只开 22/443；8780 不对外。
- `CLOUD_PROVISIONING_KEY`、`CLOUD_TOKEN_PEPPER` 用随机值，放环境文件，`chmod 600`。
- 设备令牌/用户令牌只存哈希；不记录明文。
- 只同步元数据/日志文本；不传图像。
- 先只允许测试设备/测试用户，验证后再开放。

## 备份与容量

SQLite 单文件，小 VPS 足够；每天备份：

```bash
sqlite3 /opt/findy/data/cloud.sqlite ".backup '/opt/findy/backup/cloud-$(date +%F).sqlite'"
```

- 保留最近 7–14 天；
- 监控磁盘（日志/数据库）；
- 不要在小 VPS 上跑模型/下载权重。

## 上线前检查

- [ ] `/api/v1/health` 返回 200
- [ ] 设备注册/绑定/观测/日志 API 通过
- [ ] 用户隔离/撤销授权测试
- [ ] TLS 证书有效，HTTP 跳转 HTTPS
- [ ] 日志不包含 key/token/明文密码
- [ ] 备份可恢复
- [ ] 磁盘/内存监控
