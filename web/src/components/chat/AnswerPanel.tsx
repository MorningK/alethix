import { useMemo, useState } from 'react';
import { Alert, Tag, Typography } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import { CitationDetailModal } from './CitationDetailModal';
import { CitationRef } from './CitationRef';
import type { ChatAnswer } from '@/utils/chatAdapters';
import { CITATION_DOMPURIFY_CONFIG, createAnswerMarkdownConfig } from '@/utils/citationMarkdown';
import { formatDurationAsMinutesSeconds, formatTokenCount } from '@/utils/format';
import { CONFIDENCE_COLOR, CONFIDENCE_LABEL, stopReasonMeta } from '@/utils/stopReason';

interface AnswerPanelProps {
  answer: ChatAnswer;
}

const MARKDOWN_COMPONENTS = { 'citation-ref': CitationRef };

/** 最终答案内容：Markdown 正文 + 置信度与终止原因。 */
export function AnswerPanel({ answer }: AnswerPanelProps) {
  const meta = stopReasonMeta(answer.stop_reason);
  const [activeCitationId, setActiveCitationId] = useState<string | null>(null);

  const citationExtension = useMemo(
    () => createAnswerMarkdownConfig(answer.citations),
    [answer.citations],
  );
  const markdownComponentsProps = useMemo(
    () => ({
      'citation-ref': {
        onOpen: (citationIndex: number) => {
          const citation = answer.citations[citationIndex];
          if (citation) setActiveCitationId(citation.chunk_id);
        },
      },
    }),
    [answer.citations],
  );
  const activeCitation = activeCitationId
    ? (answer.citations.find((item) => item.chunk_id === activeCitationId) ?? null)
    : null;
  const activeCitationIndex = activeCitation ? answer.citations.indexOf(activeCitation) : -1;

  return (
    <div className="paper-answer flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Tag color={CONFIDENCE_COLOR[answer.confidence]} className="paper-confidence">
          置信度：{CONFIDENCE_LABEL[answer.confidence]}
        </Tag>
        <Tag>{meta.label}</Tag>
        <Typography.Text
          type="secondary"
          className="text-xs"
          title={`${answer.token_used ?? '-'} tokens`}
        >
          共 {answer.iteration_count ?? '-'} 轮 · 耗时约{' '}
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
        config={citationExtension}
        components={MARKDOWN_COMPONENTS}
        componentsProps={markdownComponentsProps}
        dompurifyConfig={CITATION_DOMPURIFY_CONFIG}
        openLinksInNewTab
        escapeRawHtml
      />

      <CitationDetailModal
        citation={activeCitation}
        citationIndex={activeCitationIndex}
        open={activeCitation !== null}
        onClose={() => setActiveCitationId(null)}
      />
    </div>
  );
}
