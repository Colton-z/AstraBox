---
title: 隐私政策
description: Prescian Labs, LLC 如何收集、使用和保护 AstraBox Cloud 相关数据。
---

# 隐私政策

**生效日期：** 2026 年 12 月 27 日

本隐私政策说明 **Prescian Labs, LLC**（以下简称“Prescian Labs”或“我们”）在您访问 `https://www.astrabox.ai` 或使用 **AstraBox Cloud**（包括 `https://cloud.astrabox.ai` 与 `https://auth.cloud.astrabox.ai`，统称“本服务”）时如何收集、使用与保护您的信息。

AstraBox 开源代码（Apache-2.0 协议）支持自托管；当您在自有基础设施上部署自托管实例时，本隐私政策不适用于您的独立部署环境。

## 1. 我们收集的信息

### 账号与身份认证数据
当您通过我们的认证服务（`auth.cloud.astrabox.ai`）注册或登录时，我们会收集用于创建和保护账号所需的标识信息：
- **密码注册**：用户名、显示名称、电子邮箱地址以及加盐 bcrypt 密码哈希。
- **Google OAuth（`openid`、`email`、`profile`）**：您的 Google 账号标识、主邮箱地址、邮箱验证状态、显示名称及头像 URL。
- **GitHub OAuth（`read:user`、`user:email`）**：您的 GitHub 账号标识、用户名、显示名称、已验证邮箱地址及头像 URL。

### 内测申请与候补名单数据
当您提交 Private Beta 候补名单或兑换邀请码时，我们会收集您填写的电子邮箱及可选的使用场景信息。

### 工作区与服务数据
在您使用 AstraBox Cloud 期间，我们会保存运行您的隔离沙箱、会话、定时任务、上传文件及生成产物所必需的数据。

### 自带密钥（BYOK）与模型凭证
若您绑定第三方模型 API Key 或授权账号（例如 Anthropic API Key 或 OpenAI Sign in with ChatGPT Plan 会话），相关凭证会加密存储，且仅用于在您的工作区内执行您发起的请求。

### 运行与安全日志
我们会处理标准请求元数据（如 IP 地址、User-Agent、时间戳、错误诊断信息）以及防滥用验证信号（Cloudflare Turnstile 与 WAF 限流）。

## 2. 信息用途

我们仅将收集的信息用于以下目的：
- 验证身份、维护账号与会话安全；
- 创建、运行并隔离您的 AstraBox Cloud 工作区与自动化任务；
- 执行 Private Beta 邀请准入、速率限制与滥用防护；
- 发送事务性通知（例如验证码、邀请确认或重要安全提醒）；
- 响应您发送至 `support@astrabox.ai` 的支持请求。

## 3. Google API 服务用户数据政策（有限使用）

AstraBox Cloud 对从 Google API 获取信息的使用和传输遵循 **Google API Services User Data Policy**（含 **Limited Use / 有限使用**要求）：
- 我们仅请求基础身份权限（`openid`、`email`、`profile`），严格用于登录和创建/关联 AstraBox Cloud 账号。
- 我们**不会**出售 Google 用户数据。
- 我们**不会**将 Google 用户数据用于广告或营销画像。
- 除提供/保护本服务、遵守法律或经您明确授权外，我们**不会**向第三方转移 Google 用户数据。
- 我们**不会**使用 Google 用户数据或您的工作区内容训练 AI 或机器学习模型。

## 4. 基础设施与服务商

我们使用以下有限基础设施服务商来提供本服务：
- **Cloudflare**：DNS、边缘代理、WAF 限流、Turnstile 人机防护及事务性邮件路由/发送。
- **位于美国的裸金属算力服务商**：托管应用服务、数据库及隔离用户沙箱。
- **您主动选择的 LLM 提供商**：仅在您配置凭证并发起请求时接收相应内容。

我们不会向数据经纪商出售任何个人信息。

## 5. 安全与数据保留

我们通过传输层 TLS 加密、网络与沙箱隔离、严格访问控制以及密钥加密存储来保护数据。我们仅在账号存续期间，或为履行法律、安全与账务义务所必需的期限内保留相关数据。

## 6. 您的权利与账号删除

您可随时发邮件至 [support@astrabox.ai](mailto:support@astrabox.ai) 请求访问、更正、导出或删除您的账号及个人数据。核验邮箱归属后，我们会尽快处理删除请求（法律或安全审计要求保留的有限记录除外）。

您也可以随时在 Google 账号授权管理或 GitHub Authorized OAuth Apps 设置中撤销对 AstraBox Cloud 的 OAuth 授权。

## 7. 联系方式

**Prescian Labs, LLC**  
3439 SE Hawthorne Blvd #1074  
Portland, OR 97214, United States  
邮箱：[support@astrabox.ai](mailto:support@astrabox.ai)

我们可能不时更新本隐私政策，更新后的版本及生效日期将在本页公布。
