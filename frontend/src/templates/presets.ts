import fulfillment from "./fulfillment.json";
import rental from "./rental.json";
import ticket from "./ticket.json";
import rail from "./rail.json";
import dispatch from "./dispatch.json";

export const PRESETS = [
  { ...dispatch, icon: "truck", flow: ["锁舱", "改派", "交接", "退费"], requirement: dispatch.requirement.join("\n") },
  { ...rail, icon: "train", flow: ["联程", "改签", "验票", "退程"], requirement: rail.requirement.join("\n") },
  { ...ticket, icon: "ticket", flow: ["锁座", "收款", "改签", "核销"], requirement: ticket.requirement.join("\n") },
  { ...rental, icon: "camera", flow: ["预订", "领用", "归还", "结清"], requirement: rental.requirement.join("\n") },
  { ...fulfillment, icon: "box", flow: ["入库", "预留", "发货", "退货"], requirement: fulfillment.requirement.join("\n") },
  {
    label: "多仓调拨", icon: "refresh", summary: "跨仓预留、收货与撤销，防止重复记账",
    name: "多仓调拨",
    requirement: [
      "为仓管员开发适配手机的中文多仓调拨应用。按仓库和 SKU 入库，显示现存量、预留量和可用量（现存减预留），按时间倒序查询业务流水。",
      "发起调拨只预留来源仓的可用库存，不足时拒绝调拨。收货时扣减来源仓现存和预留，增加目标仓现存。撤销只释放预留。收货与撤销互斥，重复执行同一操作不重复记账。",
      "入库和调拨分别使用唯一业务单号，允许跨业务重号。同单同内容重试幂等，返回当前状态；同单不同内容报冲突。仓库、SKU、单号由 1 至 16 位大写字母或数字组成，来源仓与目标仓不能相同。数量为 1 至 1000 的正整数，拒绝布尔值、字符串和小数。",
      "使用 SQLite 事务保证持久化并防止并发超卖。失败时库存、单据和流水都保持不变。自动化验收时，甲仓入库 10 件，同时向乙仓调拨两笔各 7 件，只能成功一笔，甲仓可用 3 件。收货后甲仓剩 3 件，乙仓有 7 件。另测撤销、重复提交、非法输入与重启恢复。",
    ].join("\n"),
  },
  {
    label: "活动预约与候补", icon: "layers", summary: "限额报名、排队递补与并发抢位",
    name: "活动预约与候补",
    requirement: [
      "为活动组织者开发一个适配手机的中文预约单页，按场次设置名额，展示已确认、候补中和已取消的名单。",
      "同一人不能在同一场次重复报名。满员后按报名顺序候补，已确认的人取消时自动递补最早仍在候补的人。允许取消后重新报名。",
      "使用 SQLite 保存数据，在事务中处理并发报名和取消，防止超订或重复递补。",
      "验收时开设限额 1 人的场次。甲、乙、丙依次报名，甲取消后乙转为已确认，丙仍在候补。用自动化测试覆盖这一流程、并发抢位和重启恢复。",
    ].join("\n"),
  },
  {
    label: "个人词汇练习", icon: "book", summary: "词库管理、复习计划与学习统计",
    name: "每日词汇复习助手",
    requirement: "构建一个个人英语词汇每日复习 Web 应用，支持词库管理、按遗忘曲线推送今日单词、掌握度标记与学习进度统计。",
  },
  {
    label: "班费收支管理", icon: "wallet", summary: "成员管理、收支记录与月度报表",
    name: "班级财务记账系统",
    requirement: "开发一个班费收支管理系统，支持成员列表、收入/支出流水录入、分类筛选、余额汇总与月度报表。",
  },
  {
    label: "极简待办看板", icon: "board", summary: "任务分栏、优先级与到期提醒",
    name: "轻量任务看板",
    requirement: "实现一个个人任务看板应用，支持待办/进行中/已完成三列状态切换、优先级标签、截止日期提醒与关键词搜索。",
  },
  {
    label: "库存台账", icon: "box", summary: "出入库、低库存提醒与防超卖",
    name: "小仓库 · 库存台账",
    requirement: "开发一个中文库存台账。按唯一 SKU 登记商品、名称和库存下限，初始库存为零。支持入库、领用、按时间倒序查看每件商品的流水和结余，库存小于或等于下限时显示补货提醒。并发领用不能超卖，失败时库存和流水都保持不变。使用 SQLite 保存数据，重启后可继续使用。提供手机可用的网页和覆盖库存边界、事务回滚的自动化测试。",
  },
] as const;

export type Preset = typeof PRESETS[number];
