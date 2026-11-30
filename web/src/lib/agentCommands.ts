import type { AgentCommand } from '@axis/protocol';

export const SLASH_COMMANDS: readonly { name: AgentCommand; description: string }[] = [
  { name: 'plan', description: '只读调研并列出执行计划' },
  { name: 'goal', description: '按目标推进并验证各阶段' },
  { name: 'review', description: '只读审查并报告问题' },
  { name: 'compact', description: '整理历史并保留原始要求' },
  { name: 'remember', description: '保存一条用户确认的记忆' },
  { name: 'forget', description: '使用记忆 ID 或唯一关键词遗忘' },
  { name: 'memory', description: '查看冻结快照与待审统计' },
];
