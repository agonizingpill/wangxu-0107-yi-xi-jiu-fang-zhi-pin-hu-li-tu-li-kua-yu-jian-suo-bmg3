# 现场工作入口

CLI 和 HTTP 接受相同命令体。实物操作先执行 `intake.open`、`intake.layer` 和 `intake.care_state`。状态为 review、active、quarantine。附加材料会把在用标签退回复核，混合材料必须有两种独立的层。修订类请求带上查询所得的 `expected_revision`。

`care.restrict` 接受禁用或需现场见证。需见证的限制可用 `care.witness` 提供当前版本的支持或拒绝收据。退役用 `care.remove`。动作可以是 air、brush、solvent、rinse、press，或条件覆盖全部动作。

`lookup.search` 请求带 lookup、accession、query、source_language 和 target_language。相近词条无法自动确定时，操作员通过 `lookup.choose` 确认本次查询确实命中的词。查具体出处用 `lookup.quote`。签发使用 `packet.issue` 并带修护桌目的。已签出包固定选择，检查可用 `packet.view`、`packet.verify`、`packet.summary`。

实物见证补录或版次更新使旧查词失效后，操作员用 `lookup.renew` 续办：传旧 `lookup` 与新 `renewed_lookup`，系统按最新资料重跑原查询并另开一份查词，旧查词保持不变。仅当人工 `lookup.choose` 选定的词仍在新候选中、版次未变且当前动作仍为 supported 时才沿用（返回 `selection: carried`）；自动提议或任一条件不满足都清空选择、要求重选（`selection: reselect`）。同一旧查词的并发续办在写锁下原子认领，只接出一份新查词，重复提交返回同一份并带 `already_renewed: true`。续办链逐份记录，新查词号不能再挂到别的旧查词。

`packet.issue` 对同一 packet 号可安全重试：回执丢失后重发不会新增资料包，而是原样返回原包并带 `replayed: true`；原包已失效时只回状态与原因、不再给内容。同一查词已出包后换号再签，或把原包号挂到别的查词，都会以 `packet_conflict` 拒绝。签发瞬间若见证或版次再变，`retrieval.fresh` 判定 `lookup_stale` 并退回重查，失败事务不留下半成品包。

查阅员只能读取公开译文与当前状态。管理员可核对原样盒编号与见证收据。物件和译文资料的改动使历史包状态变为 stale，并停止返回旧词语内容。
