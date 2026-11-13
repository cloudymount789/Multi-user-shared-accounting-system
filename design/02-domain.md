# 02. 领域类清单
## 建模口径

1. 六个聚合根：`Ledger`、`Transaction`、`Refund`、`CorrectionRequest`、`Settlement`、`Budget`；聚合内部强一致，聚合之间只存 ID，不建对象引用
2. 金额统一用 `Money`，内部是 `cents: long`，所有参与计算的字段都以分为单位，尾分只在展示层转成元
3. 并发控制靠每个聚合根的 `version: int`，状态变更走状态机，非法转换直接拒绝
4. 时间统一存 UTC，展示时转本地时区；日期区间一律含首尾
5. 状态、角色、方向、类型都用枚举，不落字符串常量；历史快照用 JSON 存，只读不改
6. 类图中的属性为关键属性节选，完整字段以本表为准

---

## 领域类清单

### A. 身份与账本（M1、M2）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| User 用户 | 实体 | 账号主体，登录标识与资料归属 | userId、phone（唯一）、passwordHash、nickname、status、createdAt | 1 User — 0..\* LedgerMember；1 — 0..\* Session；1 — 0..\* OperationLog | 001、004、024 |
| Session 会话 | 实体 | 登录态与过期控制，权限变更后可整体失效 | sessionId、userId、issuedAt、expiresAt、revokedAt、clientInfo | \* — 1 User | 021、024 |
| Ledger 账本 | 聚合根 | 个人或共享账本的主体，成员与记录的归属边界 | ledgerId、name、type、ownerId、currency、status、version | 1 — 1..\* LedgerMember；1 — 0..\* Invitation；1 — 0..\* Transaction；1 — 0..\* Budget；1 — 0..\* Settlement | 001、003、004 |
| LedgerMember 成员关系 | 实体 | 用户在某账本的身份、角色与加入退出状态 | memberId、ledgerId、userId、role、status、joinedAt、exitedAt、displayName | \* — 1 Ledger；\* — 1 User；1 — 0..\* Split；1 — 0..\* RefundAllocation | 002、003、004、007 |
| Invitation 邀请 | 实体 | 邀请对象、载体、有效期与接受结果 | invitationId、ledgerId、inviterId、inviteeId、channel、token、expiresAt、status | \* — 1 Ledger；\* — 0..1 User（被邀请人） | 002 |
| OwnershipTransfer 账主转让 | 实体 | 转让发起、接任者同意与生效历史 | transferId、ledgerId、fromUserId、toUserId、status、requestedAt、acceptedAt | \* — 1 Ledger；\* — 1 User（双方各一条） | 004 |
| ExitCheckResult 退出检查结果 | 值对象 | 退出或移出的资格结论与阻塞项 | passed、blockers[] | 由 ExitCheckPort 返回，不持久化 | 003 |

### B. 记账、审核与退款（M3、M4、M5）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| Transaction 收支记录 | 聚合根 | 一笔收支的业务主体，保存录入者、实际付款人、金额、类别、时间、状态与版本 | transactionId、ledgerId、recorderId、payerId、direction、amount、categoryId、occurredAt、note、status、currentVersionNo、idempotencyKey、version | \* — 1 Ledger；\* — 1 User（录入者）；\* — 1 User（付款或收款人）；\* — 1 Category；1 — 1..\* Split；1 — 0..\* TransactionVersion；1 — 0..\* ReviewRecord；1 — 0..\* Refund；1 — 0..\* CorrectionRequest | 005、006、008、009、010、020、021 |
| TransactionVersion 历史版本 | 实体 | 每次修改或更正前后的内容快照，供追溯 | versionId、transactionId、versionNo、snapshot、changedBy、changedAt、reason | \* — 1 Transaction | 009、010、022 |
| Split 分摊明细 | 实体 | 每个参与者在本笔中的承担或所得份额 | splitId、transactionId、memberId、shareCents、ratio | \* — 1 Transaction；\* — 1 LedgerMember；同一记录同一成员唯一 | 007、010、011 |
| Category 类别 | 实体 | 收支分类，支持个人账与共享账各自维护 | categoryId、ledgerId、name、direction、icon、sortOrder、archived | \* — 0..1 Ledger（空表示系统预置）；1 — 0..\* Transaction；1 — 0..\* Budget | 005、013、014、016 |
| Attachment 附件 | 实体 | 票据图片的对象存储引用 | attachmentId、ownerType、ownerId、objectKey、mimeType、size、uploadedBy | \* — 0..1 Transaction | 005 |
| Money 金额 | 值对象 | 以分存放的金额，封装范围、精度与四则比较 | cents: long、currency | 被 Transaction.amount、Split.shareCents、Refund.amount、SettlementItem.amount、Budget.amount 引用 | 006、007、011、017 |
| TransactionStatus 状态 | 枚举 | 收支记录的五种状态 | PENDING_REVIEW、EFFECTIVE、REJECTED、WITHDRAWN、VOIDED | Transaction.status | 008、009、010 |
| ReviewRecord 审核记录 | 实体 | 提交、通过、驳回、撤回的动作留痕，自审也分别记录 | reviewId、targetType、targetId、reviewerId、action、reason、fromStatus、toStatus、versionNo、at | \* — 0..1 Transaction；\* — 0..1 Refund（两者互斥）；\* — 1 User | 008、009、022 |
| CorrectionRequest 更正与作废申请 | 聚合根 | 已生效记录的更正或作废申请，保存原因、前后快照与审核结果 | requestId、ledgerId、targetType、targetId、applicantId、type、reason、beforeSnapshot、afterDraft、status、reviewerId、reviewedAt | \* — 1 Ledger；\* — 0..1 Transaction；\* — 0..1 Refund（互斥）；\* — 1 User（申请人） | 010、011、022 |
| Refund 退款 | 聚合根 | 关联原支出的部分退款，只退原付款人，记录到账日期与状态 | refundId、ledgerId、originalTransactionId、payerId、amount、receivedAt、status、recorderId、idempotencyKey、version | \* — 1 Transaction（原支出）；\* — 1 User（收款人）；1 — 1..\* RefundAllocation；1 — 0..\* ReviewRecord；1 — 0..\* CorrectionRequest | 011、008、014 |
| RefundAllocation 退款分配 | 实体 | 本次退款按剩余可退比例分到每个成员的金额 | allocationId、refundId、memberId、amount、refundableBefore | \* — 1 Refund；\* — 1 LedgerMember | 011、007 |
| MemberRefundBalance 成员退款余额 | 值对象 | 某人当前有效份额、累计已退与剩余可退，查询时计算 | memberId、currentShare、refundedTotal、refundable | 由 Transaction、Split、Refund 计算，不落库 | 010、011 |

### C. 预算（M8）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| Budget 预算 | 聚合根 | 个人、共享、分类或活动预算的额度、范围与周期规则 | budgetId、scope、ownerId、ledgerId、categoryId、periodType、amount、startDate、endDate、enabled | \* — 0..1 Ledger；\* — 0..1 User；\* — 0..1 Category；1 — 0..\* BudgetPeriod | 016 |
| BudgetPeriod 预算周期 | 实体 | 一个具体周期的起止、已用额度与阈值触发状态 | periodId、budgetId、startDate、endDate、usedAmount、alert80At、alert100At、version | \* — 1 Budget；1 — 0..\* BudgetAlert | 016 |
| BudgetAlert 预算提醒 | 实体 | 阈值提醒的触发记录，用于同周期去重 | alertId、periodId、threshold、triggeredAt、consumedAmount | \* — 1 BudgetPeriod | 016 |

### D. 结算与往来（M6）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| Settlement 结算方案 | 聚合根 | 一次结算的净额方案、状态、锁定与取消条件 | settlementId、ledgerId、status、createdBy、createdAt、lockedAt、closedAt、cancelReason、version | \* — 1 Ledger；1 — 0..1 SettlementSnapshot；1 — 0..\* SettlementItem；1 — 0..\* Repayment；1 — 0..\* BalanceAdjustment | 017、018、019、021 |
| SettlementItem 转账建议 | 实体 | 应付方、应收方、金额与计算依据 | itemId、settlementId、fromMemberId、toMemberId、amount、basis | \* — 1 Settlement；\* — 1 LedgerMember（应付、应收各一条）；1 — 0..\* Repayment | 017 |
| SettlementSnapshot 结算快照 | 值对象 | 确认时保存的账目版本、成员净额与纳入明细 | snapshotId、settlementId、ledgerVersion、memberBalances、transactionIds[]、capturedAt | 1 — 0..1 Settlement | 017、019 |
| Repayment 还款登记 | 实体 | 线下转账的登记、撤回、拒绝与确认状态 | repaymentId、settlementId、itemId、payerId、payeeId、amount、status、registeredAt、confirmedAt、rejectReason | \* — 1 Settlement；\* — 1 SettlementItem；1 — 0..1 ReceiptConfirmation | 018、021 |
| ReceiptConfirmation 收款确认 | 实体 | 收款人对某笔还款的确认，只有确认才减少欠款 | confirmationId、repaymentId、confirmedBy、confirmedAt | 1 — 1 Repayment | 018 |
| BalanceAdjustment 往来差额 | 实体 | 结清后的补账、退款、误确认更正产生的差额，关联原业务 | adjustmentId、ledgerId、type、originalRefType、originalRefId、fromMemberId、toMemberId、amount、reason、status、settlementId | \* — 1 Ledger；\* — 0..1 Settlement（纳入的方案） | 012、018、019 |
| MemberBalance 成员往来余额 | 值对象 | 某成员的应收应付、已确认收付款、本轮剩余与后续差额 | memberId、receivable、payable、confirmedReceived、confirmedPaid、currentRoundRemaining、nextRoundDiff | 由 Settlement、Repayment、BalanceAdjustment 计算 | 012、015、018、019 |

### E. 查询统计与导出（M7）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| QueryCondition 查询条件 | 值对象 | 类别、成员、时间、金额的组合条件与合法性 | categoryIds[]、memberIds[]、dateFrom、dateTo、amountMin、amountMax、direction、keyword | 作为查询与导出的入参 | 013、023 |
| ConsumptionSummary 消费汇总 | 值对象 | 期间的原始消费、退款、净消费与分类汇总 | periodStart、periodEnd、grossConsumption、refundAmount、netConsumption、byCategory | 1 — 0..\* Category（按分类聚合） | 014 |
| MemberStatistics 成员统计 | 值对象 | 成员实际支付、承担、退款、已确认还款与待收待付 | memberId、paid、share、refunded、confirmedRepayment、receivable、payable | \* — 1 LedgerMember | 015 |
| ExportTask 导出任务 | 实体 | 导出范围、格式、结果文件与失败状态 | exportId、requesterId、ledgerId、condition、format、status、fileKey、createdAt | \* — 1 User；\* — 1 Ledger；\* — 1 QueryCondition | 023 |

### F. 日志与一致性（M9、M10）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| OperationLog 操作日志 | 实体 | 操作者、时间、对象、结果、前后值与原因的留痕 | logId、actorId、action、targetType、targetId、result、before、after、reason、traceId、at | \* — 1 User（操作者）；按 targetType 与 targetId 弱引用业务对象 | 022 |
| IdempotencyRecord 幂等记录 | 实体 | 请求键与首次结果的映射，防止重复提交 | scope、requestKey、requestHash、resultRef、createdAt、expiresAt | 无关联；唯一索引（scope、requestKey） | 020 |
| DomainEvent 领域事件 | 值对象 | 聚合状态变化的对外通知，解耦订阅方 | eventId、type、occurredAt、payload、version | 1 发布方 — 0..\* 订阅方；类型见步骤一的契约表 | 010、011、016、019、022 |

### G. 领域服务（M0 契约，M2、M3、M4、M6、M8 使用）

| 类 | 类型 | 职责 | 关键属性 | 关系与多重性 | 依据 REQ |
|---|---|---|---|---|---|
| PermissionPolicy 权限策略 | 领域服务 | 角色乘操作的判定、退出者旧账范围、私人账与手机号隔离 | 规则表（角色、操作、资源范围） | 被 M1–M11 调用，无状态 | 004、024 |
| SplitCalculator 分摊计算器 | 领域服务 | 均分尾分、自定义分摊校验、退款按剩余份额比例分配 | 成员固定顺序、最大余数法 | 被 M3、M5 调用，无状态 | 007、011 |
| TransactionStateMachine 状态机 | 领域服务 | 五状态之间允许与禁止的转换 | 转换表 | 被 M4 调用 | 008、009、010 |
| SettlementCalculator 结算计算器 | 领域服务 | 成员净额、转账建议、部分收款剩余、后续差额 | 无状态 | 被 M6 调用 | 017、018、019 |
| BudgetEvaluator 预算判定 | 领域服务 | 80%、100% 阈值跨越判定与同周期去重 | 阈值规则 | 被 M8 调用 | 016 |

### H. 端口与仓储（接口，不建实体表）

| 名称 | 定义方 | 实现方 | 用途 |
|---|---|---|---|
| MembershipReader | M2 | M1 | 权限判定时读取成员与角色，避免 M2 反向依赖 M1 |
| ExitCheckPort | M1 | M4、M5、M6 的适配器 | 退出前检查未决审核、退款申请与应收应付 |
| AttachmentStoragePort | M3 | M12 | 附件写入对象存储，数据库只存 key |
| LedgerRepository、TransactionRepository、RefundRepository、CorrectionRequestRepository、SettlementRepository、BudgetRepository、OperationLogRepository、IdempotencyRepository | 各聚合所属模块 | M12 | 每个聚合根一个仓储，只暴露聚合级操作 |

---

## 状态枚举

| 枚举 | 取值 | 依据 REQ |
| --- | --- | --- |
| TransactionStatus | PENDING_REVIEW、EFFECTIVE、REJECTED、WITHDRAWN、VOIDED | 008、009、010 |
| RefundStatus | PENDING_REVIEW、EFFECTIVE、REJECTED、WITHDRAWN、VOIDED | 011 |
| CorrectionStatus | PENDING、APPROVED、REJECTED、WITHDRAWN | 010、011 |
| SettlementStatus | DRAFT、LOCKED、PARTIALLY_PAID、CLOSED、CANCELLED | 017、018、019 |
| RepaymentStatus | PENDING、CONFIRMED、WITHDRAWN、REJECTED | 018 |
| MemberStatus | INVITED、ACTIVE、EXITED、REMOVED | 002、003 |
| TransferStatus | PENDING、ACCEPTED、REJECTED、CANCELLED | 004 |

## 聚合边界与不变量

| 聚合根 | 聚合内对象 | 必须成立的不变量 |
|---|---|---|
| Ledger | Ledger、LedgerMember、Invitation、OwnershipTransfer | 同一账本同一用户只有一个有效成员；账主唯一且必须是有效成员；个人账只有本人；退出后状态为 EXITED 且历史保留 |
| Transaction | Transaction、TransactionVersion、Split、ReviewRecord | 金额在 0.01 到 999999.99 之间且最多两位小数；分摊合计等于总额；只有一个实际付款人；共享记录初始为待审核；状态转换合法；版本号单调递增；同一幂等键只建一条 |
| Refund | Refund、RefundAllocation | 分配合计等于退款额；每人退款不超过剩余可退；收款人必须是原付款人；累计退款不超过原支出；来源已锁定时只生成差额 |
| CorrectionRequest | CorrectionRequest（引用 Transaction 或 Refund） | 批准前原记录不变；只有已生效记录可申请；更正后总额不低于累计已退，每人新份额不低于本人已退；作废要求无生效退款且未锁定 |
| Settlement | Settlement、SettlementItem、SettlementSnapshot、Repayment、ReceiptConfirmation | 同一账本最多一个未结清方案；确认后快照不变；应收合计等于应付合计；确认金额不超过剩余；全部付清才能归档 |
| Budget | Budget、BudgetPeriod、BudgetAlert | 额度为正且两位小数；活动预算起止有序，启用后固定；同周期同阈值只提醒一次 |