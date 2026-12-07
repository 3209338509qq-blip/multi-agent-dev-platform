# DailyWords 六级学习系统

本项目用于单人在本机学习，使用固定本地账号保存进度。用回环地址启动单进程服务。
同一天复用相同的单词批次。进入新一轮时，词量允许的情况下优先避开上次学习日的单词。

## 启动

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8010
```

访问 http://127.0.0.1:8010。保留相邻的 `frontend/index.html`，后端会直接提供学习首页。

## 测试

```bash
pytest -v
```
