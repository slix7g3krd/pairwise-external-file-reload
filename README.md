# pairwise-external-file-reload

## 领域

应用开发

## 主题

外部修改与自动重载冲突

## 说明

变更按版本比对、覆盖按冲突合并、读取按写入完成。

## 目录

- `desktop/__init__.py`
- `desktop/filereload.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_filereload.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
