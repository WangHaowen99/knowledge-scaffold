# 后端回归范围

完整用例保留。普通 `python -m pytest tests` 的行为不变，仍运行全部测试。
外部测试脚本默认选择核心回归；使用 `BACKEND_PROFILE=full` 运行全量，
`BACKEND_PROFILE=extended` 单独运行扩展回归。显式指定文件或用例时，脚本默认不筛选。

也可以直接运行：

```bash
python -m pytest -p tests.regression_profile --regression-profile=core tests
python -m pytest -p tests.regression_profile --regression-profile=extended tests
python -m pytest -p tests.regression_profile --regression-profile=full tests
```

`regression_profile.py` 的文件清单定义扩展范围，并在每类扩展功能中保留代表用例。
当前基线中约 3700 项进入核心回归，约 2000 项进入扩展回归；数量会随新增用例变化。
新文件默认进入核心范围。两个范围互不重叠，合起来覆盖全量用例。

核心范围包含建模与自主构建主链路、变更集合并、数据与版本保护、权限与写入守卫、
发布主链路及已修复的流水线失败用例。
扩展范围包含求解与评测优化的详细组合、旧接口兼容矩阵、插件开发工具、图示格式、
引擎协议适配、字段检查、插件存储和配置的深入回归。修改这些功能时应运行对应测试或全量回归。

筛掉的用例通过 pytest 的 deselection 报告，不计为通过或跳过。
外部脚本同时保存实际执行清单 `collected-tests.txt` 和扩展清单 `deselected-tests.txt`，
便于检查本轮覆盖范围。任何失败、收集错误或超时仍使测试失败。
