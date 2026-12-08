import { Empty, Modal, Skeleton, Typography } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import { ErrorAlert } from '@/components/common/ErrorAlert';
import { useCitationChunk } from '@/hooks/useCitationChunk';
import type { Citation } from '@/types/document';
import { SAFE_HTML_BREAK_CONFIG } from '@/utils/citationMarkdown';

interface CitationDetailModalProps {
  citation: Citation | null;
  citationIndex: number;
  open: boolean;
  onClose: () => void;
}

function QuoteContent({ content }: { content: string }) {
  return (
    <div className="paper-citation-table-scroll">
      <div className="paper-citation-quote paper-citation-quote--detail border-brand-light border-l-2 pl-3">
        <XMarkdown
          content={content}
          className="citation-markdown text-ink text-sm leading-7"
          config={SAFE_HTML_BREAK_CONFIG}
          openLinksInNewTab
          escapeRawHtml
        />
      </div>
    </div>
  );
}

/** 引用详情弹窗：短摘录快速预览，按需加载完整切片。 */
export function CitationDetailModal({
  citation,
  citationIndex,
  open,
  onClose,
}: CitationDetailModalProps) {
  const chunk = useCitationChunk({
    documentId: citation?.document_id,
    chunkId: citation?.chunk_id,
    enabled: open && Boolean(citation),
  });
  const number = citationIndex >= 0 ? `[${citationIndex + 1}]` : '[?]';

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      centered
      width="min(760px, 92vw)"
      className="paper-modal paper-citation-modal"
      styles={{ body: { maxHeight: 'min(68vh, 640px)', overflowY: 'auto' } }}
      title={citation ? `引用详情 ${number} · ${citation.filename}` : `引用详情 ${number}`}
    >
      {!citation ? (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="未找到引用详情"
          className="paper-empty py-8"
        />
      ) : (
        <div className="flex flex-col gap-3">
          <div className="text-ink-muted flex flex-wrap items-center gap-2 text-xs">
            <span>{citation.filename}</span>
            {citation.page !== null && <span>· 第 {citation.page} 页</span>}
            {citation.section && <span>· {citation.section}</span>}
            {citation.score !== undefined && <span>· 相关度 {citation.score.toFixed(2)}</span>}
          </div>

          {chunk.loading && (
            <div className="flex flex-col gap-2">
              <Typography.Text type="secondary" className="text-xs">
                正在加载完整切片，先显示当前原文摘录……
              </Typography.Text>
              <QuoteContent content={citation.quote} />
              <Skeleton active paragraph={{ rows: 3 }} />
            </div>
          )}

          {chunk.error && (
            <ErrorAlert
              message={chunk.error}
              traceId={chunk.traceId}
              onRetry={() => void chunk.refetch()}
              onClose={onClose}
            />
          )}

          {!chunk.loading && !chunk.error && chunk.data && (
            <QuoteContent content={chunk.data.content} />
          )}

          {!chunk.loading && !chunk.error && !chunk.data && (
            <div className="flex flex-col gap-2">
              <QuoteContent content={citation.quote} />
              <Typography.Text type="secondary" className="text-xs">
                完整切片暂不可用，当前显示已裁剪的原文摘录。
              </Typography.Text>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
