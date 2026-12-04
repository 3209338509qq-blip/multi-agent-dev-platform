const labels: Record<string, string> = {
  planning: "待启动", architecting: "运行中", coding: "代码生成", testing: "测试中",
  reviewing: "审查中", completed: "已交付", failed: "失败", cancelled: "已取消",
};

export function projectStatus(status: string): string {
  return labels[status] ?? status;
}
