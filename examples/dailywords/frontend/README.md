# 六级学习系统 - 前端

## 概述

单文件 HTML 前端应用，包含嵌入式 CSS 和原生 JavaScript，无需构建工具，直接通过浏览器打开即可使用（需后端 API 服务运行）。

## 功能模块

### 1. 每日单词
- 展示当天分配的单词集合（调用 `GET /api/daily`）
- 每个单词显示：单词、音标、词性、释义、例句、学习状态
- 支持操作：
  - ⭐ 收藏/取消收藏
  - ✅ 标记为「已掌握」
  - 🔄 标记为「待复习」
- 词库耗尽时自动轮转并提示

### 2. 词库管理
- 分页浏览词库（`GET /api/words`）
- 关键字搜索
- 新增单词（`POST /api/words`）
- 编辑单词（`PUT /api/words/{id}`）
- 删除单词（`DELETE /api/words/{id}`）
- 批量导入 CSV/JSON 文件（`POST /api/words/import`）

### 3. 历史回顾
- 按日期分页展示历史学习记录（`GET /api/history`）
- 显示每日单词及掌握状态、收藏标记

### 4. 设置
- 调整每日单词数量（1~50）
- 修改后从次日起生效（`PUT /api/config`）

## 技术说明

- **纯原生实现**：无任何框架或 CDN 依赖，离线可运行
- **响应式设计**：适配手机和桌面端
- **错误处理**：所有 API 调用均有 try-catch 和用户提示
- **状态管理**：使用简单的全局 `state` 对象
- **Toast 提示**：操作反馈统一使用 Toast 组件

## 使用方式

1. 确保后端服务运行在相同域名下（API 路径为 `/api/*`）
2. 用浏览器打开 `index.html`
3. 或通过任意静态服务器托管（如 `python -m http.server`）

## API 对接

| 功能 | 方法 | 路径 |
|------|------|------|
| 每日单词 | GET | `/api/daily?date=YYYY-MM-DD` |
| 词库列表 | GET | `/api/words?q=&page=&page_size=` |
| 新增单词 | POST | `/api/words` |
| 编辑单词 | PUT | `/api/words/{id}` |
| 删除单词 | DELETE | `/api/words/{id}` |
| 批量导入 | POST | `/api/words/import` |
| 更新进度 | POST | `/api/progress` |
| 历史记录 | GET | `/api/history?page=&page_size=` |
| 获取配置 | GET | `/api/config` |
| 更新配置 | PUT | `/api/config` |
| 打卡统计 | GET | `/api/stats` |

## 浏览器兼容性

支持所有现代浏览器（Chrome、Firefox、Safari、Edge）。