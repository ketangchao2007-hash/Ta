# Ta

> 作者：ink_moyuan

一个本地运行的网页应用：导入你和她（或任意两个人）的聊天记录后，配置一个兼容 OpenAI Chat Completions 的 AI 接口，AI 就会模仿其中一个人的说话口吻和你聊天。

> 请仅在拥有数据、且用于正当用途时使用本工具；请勿用于冒充他人、骚扰或侵犯隐私。

## 功能

- 本地运行，聊天记录与配置只保存在本机
- 支持任意兼容 OpenAI Chat Completions 的接口（OpenAI、DeepSeek、本地模型等）
- 附带「微信聊天导出工具」，可从本机微信数据导出聊天记录 JSON
- 附带语音导出、语音转文字等辅助脚本

## 目录结构

```
.
├── app.py                 # 主应用服务端（纯标准库，无第三方依赖）
├── index.html             # 主应用前端
├── settings.example.json  # 配置示例（复制为 settings.json 后填写）
├── export_tool/           # 微信聊天导出工具
├── tools/                 # 微信解密 / 导出 / 语音辅助脚本
└── build/                 # 打包便携版 exe 的配置与说明
```

## 快速开始（主应用）

1. 安装 Python 3.10 或更高版本。
2. 把 `settings.example.json` 复制成 `settings.json`。
3. 运行：

   ```powershell
   python app.py
   ```

4. 打开 <http://127.0.0.1:8000>。
5. 在「聊天数据」里导入聊天记录 JSON；在「AI 接口」里填写接口地址、API Key、模型名称；点击「保存设置」后即可聊天。

## 聊天记录 JSON 格式

```json
{
  "meta": {
    "persona_name": "她",
    "my_name": "我"
  },
  "messages": [
    { "sender": "我", "content": "今天怎么样？", "timestamp": "2026-01-01 12:00:00" },
    { "sender": "她", "content": "还行呀哈哈", "timestamp": "2026-01-01 12:00:10" }
  ]
}
```

- `sender` 要与设置里的「她 / 我」一致；未设置时默认按「她 / 我」识别。
- `timestamp` 可选。

## 配置项

| 字段 | 说明 |
| --- | --- |
| `api_base` | 兼容 OpenAI Chat Completions 的接口地址，例如 `https://api.openai.com/v1` |
| `api_key` | 你的密钥，只保存在本机 `settings.json` |
| `model` | 模型名称 |
| `temperature` | 采样温度（0~1，越高越多变） |
| `persona_name` / `my_name` | 要模仿的人 / 你自己的称呼 |
| `max_examples` | 注入提示词的风格示例条数 |
| `persona_description` | 关于她的补充设定（可选） |

## 微信聊天导出工具

`export_tool/` 提供图形化导出工具，可从本机微信数据库导出指定联系人的聊天记录 JSON，供主应用导入使用。

依赖：`zstandard`、`cryptography`。启动：

```powershell
cd export_tool
python app.py
```

然后打开 <http://127.0.0.1:8001>。

## 辅助工具（tools/）

位于 `tools/`，包含微信数据库解密、聊天记录导出、语音导出、silk 转 wav、语音转文字等脚本，详见各脚本头部注释。

## 依赖

主应用（`app.py`）只使用 Python 标准库，无需额外安装。

微信导出工具与语音工具需要按需安装，见 `requirements.txt`。

## 打包便携版 exe

见 [`build/README.md`](build/README.md)。

## 免责声明

本项目仅供学习与个人正当用途。请确保你拥有所处理数据的合法权利，并遵守当地法律法规。
