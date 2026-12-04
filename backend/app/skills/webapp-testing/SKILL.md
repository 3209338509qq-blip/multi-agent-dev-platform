---
name: webapp-testing
description: 设计可用键盘和浏览器自动化验证的界面，并覆盖 API 正常、边界和失败路径。
metadata:
  title: Web 应用可测性
  source: https://github.com/anthropics/skills/tree/main/skills/webapp-testing
---
以原需求和架构中的请求、响应及错误契约为准。
后端为主要接口提供真实 pytest 用例，覆盖正常响应、边界输入和无效输入。
前端使用语义化控件、关联标签和可观察的结果与错误状态，便于 Playwright 用角色、标签或可见文案定位。
浏览器验收至少检查关键流程、失败反馈和窄屏可用性。只有实际运行并得到结果才记录为通过。
