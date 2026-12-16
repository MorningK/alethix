import { createElement, type ReactNode } from 'react';
import { CopyButton, EditButton, ResearchButton } from '@/components/chat/CopyButton';
import type { Citation } from '@/types/document';
import type { Confidence, IterationRecord, StopReason } from '@/types/ask';
import type { Message } from '@/types/session';
import type { TimelineNode } from '@/types/sse';
import { stopReasonMeta } from './stopReason';

export type ChatMessageStatus = 'local' | 'loading' | 'updating' | 'success' | 'error' | 'abort';
export type ResearchStatus = 'loading' | 'success' | 'error' | 'abort';

export interface ChatAnswer {
  agent_run_id: string;
  answer: string;
  confidence: Confidence;
  stop_reason: StopReason | null;
  iteration_count: number | null;
  duration_ms: number | null;
  token_used: number | null;
  citations: Citation[];
}

export interface ChatBubbleContent {
  text: string;
  answer?: ChatAnswer;
}

export interface ChatBubbleItem {
  key: string;
  role: 'user' | 'ai';
  placement: 'start' | 'end';
  status: ChatMessageStatus;
  content: ChatBubbleContent;
  loading?: boolean;
  header?: ReactNode;
  footer?: ReactNode;
  className?: string;
  onClick?: () => void;
}

export type ResearchStepState = 'done' | 'active' | 'pending';

export interface ResearchStep {
  key: 'queries' | 'retrieved' | 'neighbor' | 'decision' | 'gap';
  title: string;
  state: ResearchStepState;
  queries?: string[];
  metrics?: string[];
  decision?: 'continue' | 'answer';
  reason?: string;
  missing?: string;
}

export interface ResearchChainItem {
  key: string;
  title: string;
  description: string;
  steps: ResearchStep[];
  status: ResearchStatus;
  collapsible: boolean;
  blink?: boolean;
}

export interface PromptItem {
  key: string;
  label: string;
  description: string;
}

export const RECOMMENDED_PROMPTS: PromptItem[] = [
  {
    key: 'risk',
    label: '梳理主要风险',
    description: '结合所选文档，说明项目面临的主要风险及原文依据',
  },
  {
    key: 'compare',
    label: '比较多篇文档',
    description: '比较所选文档对同一问题的说法是否一致，并指出差异',
  },
  {
    key: 'evidence',
    label: '核实关键结论',
    description: '查找文档中支撑核心结论的数据、定义与限制条件',
  },
];

function messageToAnswer(message: Message): ChatAnswer | undefined {
  if (message.role !== 'assistant') return undefined;
  if (!message.citations && !message.confidence) return undefined;
  return {
    agent_run_id: message.agent_run_id ?? '',
    answer: message.content,
    confidence: message.confidence ?? 'medium',
    stop_reason: message.stop_reason ?? null,
    iteration_count: message.iteration_count ?? null,
    duration_ms: message.duration_ms ?? null,
    token_used: message.token_used ?? null,
    citations: message.citations ?? [],
  };
}

function assistantActions(
  text: string,
  options: { runId?: string | null; selected?: boolean; onSelectRun?: () => void } = {},
): ReactNode {
  const active = Boolean(options.selected);
  const children: ReactNode[] = [];
  if (options.runId) {
    children.push(
      createElement(ResearchButton, {
        active,
        onClick: options.onSelectRun ?? (() => undefined),
      }),
    );
  }
  if (active) {
    children.push(createElement('span', { className: 'paper-research-active-label' }, '正在查看'));
  }
  children.push(createElement(CopyButton, { text, label: '复制回复' }));
  return createElement(
    'div',
    {
      className: `paper-bubble-actions paper-bubble-header-actions${
        active ? ' paper-bubble-header-actions--active' : ''
      }`,
    },
    ...children,
  );
}

function questionActions(text: string, onEditQuestion?: (question: string) => void): ReactNode {
  return createElement(
    'div',
    { className: 'paper-bubble-actions' },
    createElement(CopyButton, { text, label: '复制提问' }),
    createElement(EditButton, {
      disabled: !text,
      onClick: () => onEditQuestion?.(text),
    }),
  );
}

export function toBubbleItems(params: {
  history: Message[];
  currentQuestion: string | null;
  running: boolean;
  finalAnswer: ChatAnswer | null;
  error: string | null;
  aborted: boolean;
  selectedRunId?: string | null;
  onSelectRun?: (runId: string, message: Message) => void;
  onEditQuestion?: (question: string) => void;
}): ChatBubbleItem[] {
  const {
    history,
    currentQuestion,
    running,
    finalAnswer,
    error,
    aborted,
    selectedRunId,
    onSelectRun,
    onEditQuestion,
  } = params;
  const items: ChatBubbleItem[] = history.map((message) => {
    const runId = message.agent_run_id;
    const hasResearch = Boolean(runId && message.iterations?.length);
    const selectableRunId = hasResearch && runId ? runId : null;
    return {
      key: `history-${message.message_id}`,
      role: message.role === 'user' ? 'user' : 'ai',
      placement: message.role === 'user' ? 'end' : 'start',
      status: 'success',
      content: { text: message.content, answer: messageToAnswer(message) },
      className: selectableRunId
        ? `paper-chat-bubble--selectable${selectableRunId === selectedRunId ? ' paper-chat-bubble--selected' : ''}`
        : undefined,
      header:
        message.role === 'user'
          ? undefined
          : assistantActions(message.content, {
              runId: selectableRunId,
              selected: selectableRunId === selectedRunId,
              onSelectRun: selectableRunId
                ? () => onSelectRun?.(selectableRunId, message)
                : undefined,
            }),
      onClick: selectableRunId ? () => onSelectRun?.(selectableRunId, message) : undefined,
      // 不要给 assistant 气泡写入 footer: undefined，否则会覆盖 role 中的引用来源 footer。
      ...(message.role === 'user'
        ? { footer: questionActions(message.content, onEditQuestion) }
        : {}),
    };
  });

  if (currentQuestion) {
    items.push({
      key: `current-question-${items.length}`,
      role: 'user',
      placement: 'end',
      status: 'success',
      content: { text: currentQuestion },
      footer: questionActions(currentQuestion, onEditQuestion),
    });
  }

  if (finalAnswer) {
    items.push({
      key: `current-answer-${finalAnswer.agent_run_id}`,
      role: 'ai',
      placement: 'start',
      status: 'success',
      content: { text: finalAnswer.answer, answer: finalAnswer },
      header: assistantActions(finalAnswer.answer),
    });
  } else if (error || aborted) {
    items.push({
      key: 'current-status',
      role: 'ai',
      placement: 'start',
      status: aborted ? 'abort' : 'error',
      content: { text: error ?? '调研已停止' },
    });
  } else if (running) {
    items.push({
      key: 'current-loading',
      role: 'ai',
      placement: 'start',
      status: 'loading',
      loading: true,
      content: { text: '' },
    });
  }

  return items;
}

export function toResearchChainItems(
  nodes: TimelineNode[],
  finalAnswer: ChatAnswer | null,
): ResearchChainItem[] {
  return nodes.map((node) => {
    const status: ResearchStatus = node.loading
      ? 'loading'
      : finalAnswer && node.decision === 'answer'
        ? stopReasonMeta(finalAnswer.stop_reason).tone === 'error'
          ? 'error'
          : 'success'
        : 'success';

    const hasRetrieved = node.retrieved_chunk_count !== undefined;
    const hasDecision = node.decision !== undefined;
    const waitingState: ResearchStepState = node.loading ? 'active' : 'pending';
    const neighborChunkCount = node.neighbor_chunk_count ?? 0;
    const steps: ResearchStep[] = [
      {
        key: 'queries',
        title: '生成查询',
        state: 'done',
        queries: node.queries,
      },
      {
        key: 'retrieved',
        title: '召回证据',
        state: hasRetrieved ? 'done' : waitingState,
        metrics: hasRetrieved
          ? [
              `召回 ${node.retrieved_chunk_count ?? 0} 条`,
              `新增 ${node.new_chunk_count ?? 0} 条`,
              ...(node.max_score !== undefined && node.max_score !== null
                ? [`最高分 ${node.max_score.toFixed(2)}`]
                : []),
            ]
          : undefined,
      },
    ];

    if (neighborChunkCount > 0) {
      steps.push({
        key: 'neighbor',
        title: '相邻分片补召',
        state: hasRetrieved ? 'done' : waitingState,
        metrics: [`补召 ${neighborChunkCount} 条`],
      });
    }

    steps.push({
      key: 'decision',
      title: '判定动向',
      state: hasDecision ? 'done' : hasRetrieved ? waitingState : 'pending',
      decision: hasDecision ? node.decision : undefined,
      reason: node.reason,
      metrics: hasDecision
        ? [`新发现 ${node.findings_count ?? 0} 项`, `冲突 ${node.conflicts_count ?? 0} 项`]
        : undefined,
    });

    const missing = node.missing_information?.trim();
    steps.push({
      key: 'gap',
      title: '信息缺口',
      state: missing ? 'done' : hasDecision ? 'done' : hasRetrieved ? waitingState : 'pending',
      missing: missing || (hasDecision ? '未记录额外缺口' : undefined),
    });

    return {
      key: `iter-${node.iteration}`,
      title: `第 ${node.iteration} 轮检索`,
      description: node.queries.join('；') || '未生成新查询',
      steps,
      status,
      collapsible: true,
      blink: node.loading,
    };
  });
}

export function iterationsToTimelineNodes(iterations: IterationRecord[]): TimelineNode[] {
  return iterations.map((item) => ({
    iteration: item.iteration,
    queries: item.queries,
    retrieved_chunk_count: item.retrieved_chunk_count,
    new_chunk_count: item.new_chunk_count,
    max_score: item.max_score ?? undefined,
    neighbor_chunk_count: item.neighbor_chunk_count ?? 0,
    findings_count: item.findings.length,
    conflicts_count: item.conflicts.length,
    decision: item.decision,
    reason: item.reason,
    missing_information: item.missing_information ?? undefined,
    loading: false,
  }));
}

export function toResearchChainItemsFromMessage(message: Message): ResearchChainItem[] {
  return toResearchChainItems(
    iterationsToTimelineNodes(message.iterations ?? []),
    messageToAnswer(message) ?? null,
  );
}
