import { useState } from 'react';
import { Button, Collapse, Empty, Typography } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import type { Citation } from '@/types/document';
import { SAFE_HTML_BREAK_CONFIG } from '@/utils/citationMarkdown';
import { CitationDetailModal } from './CitationDetailModal';

interface CitationListProps {
  citations: Citation[];
  defaultOpen?: boolean;
}

/** 引用区：元数据保持纯文本，原文摘录用 XMarkdown 紧凑渲染。 */
export function CitationList({ citations, defaultOpen = false }: CitationListProps) {
  const [activeChunkId, setActiveChunkId] = useState<string | null>(null);

  if (citations.length === 0) {
    return (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="未能定位到可核验的原文依据"
        className="paper-empty py-4"
      />
    );
  }

  const activeIndex = activeChunkId
    ? citations.findIndex((item) => item.chunk_id === activeChunkId)
    : -1;
  const active = activeIndex >= 0 ? citations[activeIndex] : null;

  return (
    <>
      <Collapse
        ghost
        className="paper-citations"
        defaultActiveKey={defaultOpen ? ['citations'] : []}
        items={[
          {
            key: 'citations',
            label: <Typography.Text strong>引用来源（{citations.length}）</Typography.Text>,
            children: (
              <div className="flex flex-col gap-3">
                {citations.map((citation, index) => (
                  <div
                    key={citation.chunk_id}
                    className="paper-citation flex flex-col gap-1 px-4 py-3"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Typography.Text className="paper-citation-name text-xs font-medium">
                        [{index + 1}] {citation.filename}
                      </Typography.Text>
                      {citation.page !== null && (
                        <Typography.Text type="secondary" className="text-xs">
                          第 {citation.page} 页
                        </Typography.Text>
                      )}
                      {citation.section && (
                        <Typography.Text type="secondary" className="text-xs">
                          {citation.section}
                        </Typography.Text>
                      )}
                      <Button
                        type="link"
                        size="small"
                        className="paper-citation-detail-link"
                        onClick={() => setActiveChunkId(citation.chunk_id)}
                      >
                        查看完整切片
                      </Button>
                    </div>
                    <div className="paper-citation-quote border-brand-light border-l-2 pl-3">
                      <XMarkdown
                        content={citation.quote}
                        className="citation-markdown text-ink-muted text-xs"
                        config={SAFE_HTML_BREAK_CONFIG}
                        openLinksInNewTab
                        escapeRawHtml
                      />
                    </div>
                  </div>
                ))}
              </div>
            ),
          },
        ]}
      />
      <CitationDetailModal
        citation={active}
        citationIndex={activeIndex}
        open={active !== null}
        onClose={() => setActiveChunkId(null)}
      />
    </>
  );
}
