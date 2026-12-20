# MCP 用户身份委托接入

管理员可在 Manager 的远程预置 MCP 模板中开启「向 MCP 传递用户身份」。默认关闭。开启后，Swarm 将请求经身份委托代理转发，下游 MCP 无需接收企业 OAuth 访问令牌。

本功能需要企业栈启用可信层。管理员填写固定的 HTTP(S) 服务地址，并通过可信渠道将接收方标识和工作台公钥来源交给下游团队。生产服务使用 HTTPS。接收方标识 `delegation_audience` 留空时取 MCP 名称，格式为 `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`。内部服务的接收方标识不能用于此开关。`delegate_user_identity` 与旧字段 `forward_user_token` 不能同时为 true。旧字段的界面已隐藏，已有模板编辑保存会保留原值。

仅 Manager 下发并分配给当前 Agent 的模板可以启用委托。工作台自建连接器、同名连接器及粘贴的 JSON 都不能自行获得授权。模板静态 `headers`、`auth_headers` 会在代理端添加，TLS 校验使用 `server_tls_verify`。`Authorization`、`X-User-Token`、`X-Swarm-Ticket` 不会发给下游；静态 API Key 请使用服务约定的独立请求头，例如 `X-Api-Key`。

## 请求头和令牌

请求头格式如下，值是紧凑格式的签名 JWT，没有 `Bearer ` 前缀。下例只有占位符。

```http
X-Delegation-Token: <signed-jwt>
```

| 字段 | 含义 |
| --- | --- |
| `iss` | 签发方，标准部署为 `swarm` |
| `aud` | 本 MCP 的接收方标识，必须与下游预配置的值一致 |
| `sub` | 平台 `user_id`。OAuth 2.0 按部署示例使用 `external_subject` 策略时，是 UserInfo 中去掉 `uuid~` 前缀后的值；其他身份策略以平台实际 user_id 为准 |
| `tenant` | 当前用户所在的组织／租户标识，下游应与 `sub` 一起用于隔离授权 |
| `act` | 代表用户执行请求的参与者对象，例如 `{"sub":"mcp:reports"}` |
| `scope` | 空格分隔的权限，本开关签发 `mcp:invoke`；环境变量名单中的知识连接器仍使用 `kb:read` |
| `exp` | 令牌过期时间，Unix 秒。默认有效期最多 600 秒，且不超过票据授权期限 |

下游必须验证 Ed25519 签名、固定的 `iss`、预配置的 `aud` 和 `exp`，再读取 `sub`。不要使用令牌自己声明的算法或接收方替代下游配置。下游还应要求 `scope` 包含 `mcp:invoke`，检查 `sub`、`tenant`、`act` 的结构，并执行自己的业务权限判断。身份委托不表示用户可以访问全部业务数据。

## 获取公钥

能访问工作台的下游可从 `https://work.example.org/.well-known/jwks.json` 获取 JWKS，其中 `work.example.org` 替换为工作台域名。此接口仅允许 GET/HEAD，不需要登录；它只发布公钥，不开放 `/trust/v1/*`。下游可缓存公钥，遇到未知 `kid` 时重新获取一次，并限制刷新频率。

不能访问工作台的下游可由部署管理员在 Compose 目录运行：

```bash
./kbsuite.sh trust-jwks
./kbsuite.sh trust-jwks public-jwks.json
```

第一条把当前运行中企业栈的 JWKS 打印到标准输出，第二条创建指定文件；文件已存在时拒绝覆盖。栈未启动或无法取得公钥时返回非零状态并报错。自定义 Compose 项目可设置 `KBS_ENTERPRISE_PROJECT`，该命令也读取 `deploy.env` 中的同名设置。管理员通过可信渠道将公钥文件交给下游。命令只读取公开 HTTP 接口，不导出签名私钥。

签名私钥保存在 `trust-state` 数据卷中的 `signing.pem`，首次启动生成，不自动轮换。保留数据卷的重启或升级不会更换密钥。重装并丢失数据卷会生成新密钥，旧公钥将无法验证新令牌。管理员应核对新 JWKS 来源，通知下游更新缓存或离线文件，并在更新前拒绝未知密钥；不要关闭验签。备份和恢复私钥应遵守部署密钥管理流程，私钥不能发给下游。

## Python 验签示例

安装 `PyJWT[crypto]` 后，将下列代码保存为 `verify_mcp_identity.py`。代码接收请求头中的令牌字符串、可信渠道获取的 JWKS 和本服务固定的接收方标识。测试数据和令牌应在测试运行时生成，不要写入代码或日志。

```python
import json
import sys

import jwt


def verify_identity(token, jwks, expected_audience):
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "EdDSA":
        raise ValueError("Unexpected signing algorithm")
    matches = [key for key in jwks.get("keys", []) if key.get("kid") == header.get("kid")]
    if len(matches) != 1:
        raise ValueError("Unknown or ambiguous signing key")
    key = matches[0]
    if key.get("kty") != "OKP" or key.get("crv") != "Ed25519" or "d" in key:
        raise ValueError("Expected a public Ed25519 key")
    claims = jwt.decode(
        token, jwt.PyJWK.from_dict(key).key, algorithms=["EdDSA"],
        issuer="swarm", audience=expected_audience,
        options={"require": ["iss", "aud", "sub", "tenant", "act", "scope", "exp"]},
    )
    if not all(isinstance(claims[field], str) and claims[field] for field in ("sub", "tenant")):
        raise ValueError("Missing user or tenant")
    actor = claims["act"]
    if not isinstance(actor, dict) or not isinstance(actor.get("sub"), str) or not actor["sub"]:
        raise ValueError("Missing actor")
    if not isinstance(claims["scope"], str) or "mcp:invoke" not in claims["scope"].split():
        raise ValueError("Missing MCP permission")
    return claims


if __name__ == "__main__":
    # Read the token from stdin so it does not appear in process arguments.
    with open(sys.argv[1], encoding="utf-8") as source:
        keys = json.load(source)
    identity = verify_identity(sys.stdin.read().strip(), keys, sys.argv[2])
    print(identity["sub"])
```

命令用法为 `python verify_mcp_identity.py public-jwks.json reports-api`，从标准输入提供待验签令牌。服务集成时直接调用 `verify_identity(request.headers["X-Delegation-Token"], trusted_jwks, "reports-api")`，验证失败返回拒绝响应。令牌中没有企业 access token，本功能不依赖 OAuth handoff。

`handoff_access_token` 默认改为 `false`，省略该字段的已有配置也会关闭企业 access token 交接；显式配置 `true` 仍生效。需要员工令牌转发或让动态令牌网关收到企业令牌时，请在 `connections.json` 的对应连接中显式写入 `"handoff_access_token": true`。
