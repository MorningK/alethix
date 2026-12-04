import { Alert, Tag, Typography } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import type { ChatAnswer } from '@/utils/chatAdapters';
import { formatDurationAsMinutesSeconds, formatTokenCount } from '@/utils/format';
import { CONFIDENCE_COLOR, CONFIDENCE_LABEL, stopReasonMeta } from '@/utils/stopReason';

interface AnswerPanelProps {
  answer: ChatAnswer;
}

/** 最终答案内容：Markdown 正文 + 置信度与终止原因。 */
export function AnswerPanel({ answer }: AnswerPanelProps) {
  const meta = stopReasonMeta(answer.stop_reason);

  return (
    <div className="paper-answer flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Tag color={CONFIDENCE_COLOR[answer.confidence]} className="paper-confidence">
          置信度：{CONFIDENCE_LABEL[answer.confidence]}
        </Tag>
        <Tag>{meta.label}</Tag>
        <Typography.Text type="secondary" className="text-xs" title={`${answer.token_used} tokens`}>
          共 {answer.iteration_count} 轮 · 耗时约{' '}
          {formatDurationAsMinutesSeconds(answer.duration_ms)} · 消耗{' '}
          {formatTokenCount(answer.token_used)} tokens
        </Typography.Text>
      </div>

      <Alert
        type={meta.tone}
        showIcon
        title={meta.label}
        description={meta.description}
        className="paper-stop-alert"
      />

      <XMarkdown
        content={answer.answer}
        className="x-markdown-light text-ink text-sm leading-7"
        openLinksInNewTab
        escapeRawHtml
      />
    </div>
  );
}
