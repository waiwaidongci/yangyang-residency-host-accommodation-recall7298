# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

`stage-host-rooms` 的行可选带门牌字段（`door`、`doorplate_id`、`house_number`、
`property_id` 等）或 `address`。缺少这些字段的行沿用编号，兼容既有来源。可用
`inspect-host-doors` 查看同一门牌合并后的唯一房产及 `source_ids`；`recall-residency-hosts`
每个门牌最多给一个候选，候选的 `claims[].subject` 是门牌键，审批占用按门牌写入。
