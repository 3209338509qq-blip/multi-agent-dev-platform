---
name: verification-before-completion
description: 用实际测试结果和代码检查证据作出交付审查结论，标出未覆盖的验收范围。
metadata:
  title: 交付证据核对
  source: https://github.com/obra/superpowers/blob/main/skills/verification-before-completion/SKILL.md
---
先读取上游 Test Agent 的退出码和通过、失败、跳过统计，再核对具体源码和用户的验收要求。
分别说明实际执行的测试、静态检查的发现及尚无运行证据的项目。后端 pytest 的结果仅能证明已执行的断言。
发现阻断项时，返回文件、触发条件和修复建议。报告沿用现有审查 JSON 格式。
