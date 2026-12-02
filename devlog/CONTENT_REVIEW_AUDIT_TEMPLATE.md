# SINOSHOP Content Review Audit Ledger / 内容审核存证台账

> Append-only / 只追加：每行含 UTC 时间、判定、SHA-256、原因代码、规则版本与复审任务链接。禁止删改历史行。
> Privacy / 隐私：只存内容摘要与来源链接，不存正文、图片、附件或个人信息。
> Verdict / 裁定：ALLOW、REVIEW、BLOCK 由脚本退出码与输出判定；终审仅由授权维护者完成。

| UTC | Verdict | Interaction | Content SHA-256 | Reason codes | Rule version | Review task |
|---|---|---|---|---|---|---|
| YYYY-MM-DDTHH:MM:SSZ | ALLOW / REVIEW / BLOCK | kind#number | `sha256-hex` | CODE_1,CODE_2 | V1.0-P0 | issue-url |

## Field notes / 字段说明

- `Interaction`：事件类型与目标编号，例如 `issue_comment#123`。
- `Content SHA-256`：对提交正文 UTF-8 字节计算的摘要，可独立复核。
- `Reason codes`：公开类别代码，不记录内部词库或命中词原文。
- `Review task`：REVIEW / BLOCK 自动生成的单人复审任务链接；ALLOW 可记 `-`。
- `Appeal`：申诉结论写回复审任务，不另建重复台账行。
