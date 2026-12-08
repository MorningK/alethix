import { Empty, Modal } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import type { Citation } from '@/types/document';

interface CitationDetailModalProps {
  citation: Citation | null;
  citationIndex: number;
  open: boolean;
  onClose: () => void;
}

/** 引用详情弹窗：按正文数字标号查看对应文件、位置与原文摘录。 */
export function CitationDetailModal({
  citation,
  citationIndex,
  open,
  onClose,
}: CitationDetailModalProps) {
  const number = citationIndex >= 0 ? `[${citationIndex + 1}]` : '[?]';

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      className="paper-modal"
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
          <div className="paper-citation-quote border-brand-light border-l-2 pl-3">
            <XMarkdown
              content={citation.quote}
              className="citation-markdown text-ink text-sm"
              openLinksInNewTab
              escapeRawHtml
            />
          </div>
        </div>
      )}
    </Modal>
  );
}
