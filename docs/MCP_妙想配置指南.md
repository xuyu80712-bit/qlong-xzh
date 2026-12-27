# 妙想 MCP Server 配置指南

> ⚠️ 请勿把真实 API Key 提交到仓库。密钥统一放在项目根 `.env` 的 `MX_API_KEY`，或 `var/settings.json` 的 `mx_apikey`（两者均已 gitignore）。下文占位符处填你自己的 Key。

## 已获取的凭证

- **API Key**: `<在此填写你的妙想 API Key>`
- **MCP Server URL**: `https://mxapi.eastmoney.com/mxds/mcp`
- **传输协议**: StreamableHttp

## 配置步骤（OpenClaw/妙想Claw）

### 1. 修改配置文件

在 `~/.openclaw/openclaw.json`（或 `%LOCALAPPDATA%\openclaw\openclaw.json`）中添加：

```json
{
  "mcp": {
    "servers": {
      "mx-ds-mcp": {
        "url": "https://mxapi.eastmoney.com/mxds/mcp",
        "transport": "streamable-http",
        "connectTimeout": 10,
        "timeout": 120,
        "headers": {
          "em_api_key": "<在此填写你的妙想 API Key>"
        }
      }
    }
  }
}
```

### 2. 重启

- **妙想Claw**: 点击右上角齿轮图标 → "重启妙想Claw"
- **原生 OpenClaw**: 输入指令"帮我重启网关"

### 3. 验证

在对话中输入：
> 使用 mx-ds-mcp 查询贵州茅台最新价

## 测试脚本

```powershell
# 测试 MCP 连接
curl.exe -s "https://mxapi.eastmoney.com/mxds/mcp" -H "em_api_key: <在此填写你的妙想 API Key>" | ConvertFrom-Json
```

## 常见问题

1. **405 Method Not Allowed**: 需要特定的请求方式（可能是 POST 或带有特定 content-type）
2. **密钥不存在**: 检查 API Key 是否正确
3. **超时**: 增大 `timeout` 值到 120 秒

## 配置完成

✅ MCP 已配置，重启后生效。