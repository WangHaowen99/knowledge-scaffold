# WeKnora 权限实测

在本机 WeKnora v0.9.0 通过公开 API 创建 `authzfx-` 开头的合成场景，再用密码登录或测试密钥采集列表、详情和检索的权限判定。以 `authz/model/tests/cases.md` 和 OpenFGA 断言为期望，多工作空间取最高读类权限。

## 运行

使用 Python 3.11，`compare.py` 需要 `PyYAML`。在本目录运行以下命令。将 `WEKNORA_BASE_URL` 设为本机回环实例的地址，可附带 `/api/v1`。

```sh
export WEKNORA_BASE_URL='<本机实例地址>'
python3.11 -B seed.py --baseline
python3.11 -B seed.py
python3.11 -B collect.py
python3.11 -B seed.py --share-all
python3.11 -B collect.py
python3.11 -B compare.py
```

`--baseline` 撤销本工具创建的 `all` 共享，恢复 `selected` 基线。首次采集后用 `--share-all` 启用 `all` 共享。无参数重跑 `seed.py` 保留当前阶段。全权限密钥有效期为一天，过期后复测需要一套新场景。`retrieve` 密钥限于 S 的自有库 `s_demo`。采集使用纯关键词检索。短期密钥确认过期后参与采集，HTTP 401（认证失败）、403、404 均记为拒绝。

对象映射和凭据保存在 `~/.config/ks-authz/weknora-fixture.json`，两个阶段的脱敏观测保存在同目录的 `weknora-observed.json`。两个文件的权限均为 `600`。`compare.py` 将 Markdown 表格写到标准输出。

## 清理

在测试实例中按映射核对每项 ID 和 `authzfx-` 名称。由合成空间 owner 撤销剩余测试密钥、取消待接受邀请，并移除测试共享、智能体、库、模型和共享空间。由测试实例管理员核对并清理合成账号及注册自动生成的个人空间。服务端清理完成后再删除两个本地状态文件。
