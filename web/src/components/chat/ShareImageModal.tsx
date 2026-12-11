import { useMemo, useRef, useState } from 'react';
import { App, Button, Checkbox, Empty, Modal, Spin, Typography } from 'antd';
import { XMarkdown } from '@ant-design/x-markdown';
import { useQuery } from '@tanstack/react-query';
import dayjs from 'dayjs';
import { toPng } from 'html-to-image';
import { listAllMessages } from '@/api/sessions';
import type { Confidence, StopReason } from '@/types/ask';
import type { Citation } from '@/types/document';
import type { Message } from '@/types/session';
import { CITATION_DOMPURIFY_CONFIG, createAnswerMarkdownConfig } from '@/utils/citationMarkdown';
import { formatDurationAsMinutesSeconds, formatTokenCount } from '@/utils/format';
import { CONFIDENCE_LABEL, stopReasonMeta } from '@/utils/stopReason';
import { CitationRef } from './CitationRef';

interface ShareImageModalProps {
  open: boolean;
  sessionId: string | null;
  title?: string | null;
  onClose: () => void;
}

interface SharePair {
  id: string;
  question: string;
  answer: string;
  confidence?: Confidence;
  stopReason?: StopReason | null;
  iterationCount?: number | null;
  durationMs?: number | null;
  tokenUsed?: number | null;
  citations: Citation[];
}

const MARKDOWN_COMPONENTS = { 'citation-ref': CitationRef };

function excerpt(text: string, max: number): string {
  const normalized = text.replace(/\s+/g, ' ').trim();
  return normalized.length > max ? `${normalized.slice(0, max)}…` : normalized;
}

/** 按时间顺序把每条回答与其前一条提问配成问答对；未产生回答的提问忽略。 */
function buildPairs(messages: Message[]): SharePair[] {
  const pairs: SharePair[] = [];
  let pendingQuestion: Message | null = null;

  for (const message of messages) {
    if (message.role === 'user') {
      pendingQuestion = message;
      continue;
    }
    if (pendingQuestion) {
      pairs.push({
        id: message.message_id,
        question: pendingQuestion.content,
        answer: message.content,
        confidence: message.confidence,
        stopReason: message.stop_reason,
        iterationCount: message.iteration_count,
        durationMs: message.duration_ms,
        tokenUsed: message.token_used,
        citations: message.citations ?? [],
      });
    }
    pendingQuestion = null;
  }

  return pairs;
}

/** 分享为图片：默认全选当前会话问答，勾选后预览并导出 PNG。 */
export function ShareImageModal({ open, sessionId, title, onClose }: ShareImageModalProps) {
  const { message } = App.useApp();
  const previewRef = useRef<HTMLDivElement>(null);
  const [excluded, setExcluded] = useState<{ sessionId: string | null; ids: string[] }>({
    sessionId: null,
    ids: [],
  });
  const [generating, setGenerating] = useState(false);

  const messagesQuery = useQuery({
    queryKey: ['share-messages', sessionId, open],
    queryFn: () => listAllMessages(sessionId as string),
    enabled: open && Boolean(sessionId),
    staleTime: 0,
  });

  const pairs = useMemo(() => buildPairs(messagesQuery.data ?? []), [messagesQuery.data]);
  const excludedIds = excluded.sessionId === sessionId ? excluded.ids : [];
  const selectedPairs = pairs.filter((pair) => !excludedIds.includes(pair.id));
  const selectedSet = new Set(selectedPairs.map((pair) => pair.id));
  const markdownByPairId = useMemo(
    () =>
      new Map(pairs.map((pair) => [pair.id, createAnswerMarkdownConfig(pair.citations)] as const)),
    [pairs],
  );

  const togglePair = (id: string, checked: boolean) => {
    setExcluded((prev) => {
      const ids = prev.sessionId === sessionId ? prev.ids : [];
      return { sessionId, ids: checked ? ids.filter((item) => item !== id) : [...ids, id] };
    });
  };

  const handleExport = async () => {
    const node = previewRef.current;
    if (!node || selectedPairs.length === 0) return;
    setGenerating(true);
    try {
      const dataUrl = await toPng(node, {
        pixelRatio: 2,
        backgroundColor: '#fffdf7',
        cacheBust: true,
      });
      const link = document.createElement('a');
      link.download = `${title?.trim() || '对话'}-分享-${dayjs().format('YYYYMMDD-HHmm')}.png`;
      link.href = dataUrl;
      link.click();
      message.success('图片已生成');
    } catch (error) {
      console.error('[share] 生成图片失败', error);
      message.error('图片生成失败，请减少选中问答后重试');
    } finally {
      setGenerating(false);
    }
  };

  return (
    <Modal
      open={open}
      title="分享为图片"
      width={960}
      className="paper-share-modal"
      onCancel={onClose}
      footer={[
        <Button key="cancel" onClick={onClose}>
          关闭
        </Button>,
        <Button
          key="export"
          type="primary"
          loading={generating}
          disabled={messagesQuery.isFetching || selectedPairs.length === 0}
          onClick={handleExport}
        >
          下载图片
        </Button>,
      ]}
    >
      <Spin spinning={messagesQuery.isFetching}>
        {messagesQuery.isError ? (
          <Empty description="会话历史加载失败，请关闭后重试" />
        ) : pairs.length === 0 ? (
          <Empty description="当前会话暂无可分享的问答" />
        ) : (
          <>
            <div className="paper-share-toolbar">
              <Typography.Text type="secondary">
                已选 {selectedPairs.length} / {pairs.length} 组问答
              </Typography.Text>
              <div className="flex gap-2">
                <Button size="small" onClick={() => setExcluded({ sessionId, ids: [] })}>
                  全选
                </Button>
                <Button
                  size="small"
                  disabled={selectedPairs.length === 0}
                  onClick={() => setExcluded({ sessionId, ids: pairs.map((pair) => pair.id) })}
                >
                  清空
                </Button>
              </div>
            </div>

            <div className="paper-share-layout">
              <div className="paper-share-list">
                {pairs.map((pair) => (
                  <Checkbox
                    key={pair.id}
                    className="paper-share-option"
                    checked={selectedSet.has(pair.id)}
                    onChange={(event) => togglePair(pair.id, event.target.checked)}
                  >
                    <span className="paper-share-option-question">
                      {excerpt(pair.question, 90)}
                    </span>
                    <span className="paper-share-option-answer">{excerpt(pair.answer, 110)}</span>
                  </Checkbox>
                ))}
              </div>

              <div className="paper-share-preview-wrap">
                <div ref={previewRef} className="paper-share-card">
                  <div className="paper-share-card-header">
                    <div className="paper-share-card-title">{title?.trim() || '对话分享'}</div>
                    <div className="paper-share-card-subtitle">
                      导出于 {dayjs().format('YYYY-MM-DD HH:mm')} · 共 {selectedPairs.length} 组问答
                    </div>
                  </div>

                  {selectedPairs.length === 0 && (
                    <div className="paper-share-card-empty">请至少选择一组问答</div>
                  )}

                  {selectedPairs.map((pair) => {
                    const markdownConfig = markdownByPairId.get(pair.id);
                    const confidence = pair.confidence ?? 'medium';
                    const stopMeta = stopReasonMeta(pair.stopReason ?? null);
                    return (
                      <section key={pair.id} className="paper-share-pair">
                        <div className="paper-share-q">
                          <span className="paper-share-tag">问</span>
                          <div className="paper-share-question-text whitespace-pre-wrap">
                            {pair.question}
                          </div>
                        </div>
                        <div className="paper-share-a">
                          <span className="paper-share-tag paper-share-tag--answer">答</span>
                          <div className="paper-share-answer-body">
                            {markdownConfig && (
                              <XMarkdown
                                content={pair.answer}
                                className="paper-share-markdown"
                                config={markdownConfig}
                                components={MARKDOWN_COMPONENTS}
                                dompurifyConfig={CITATION_DOMPURIFY_CONFIG}
                                openLinksInNewTab
                                escapeRawHtml
                              />
                            )}
                            <div className="paper-share-meta">
                              置信度：{CONFIDENCE_LABEL[confidence]} · {stopMeta.label} · 共{' '}
                              {pair.iterationCount ?? '-'} 轮 · 耗时约{' '}
                              {formatDurationAsMinutesSeconds(pair.durationMs ?? null)} · 消耗{' '}
                              {formatTokenCount(pair.tokenUsed ?? null)} tokens
                            </div>
                            {pair.citations.length > 0 && (
                              <div className="paper-share-citations">
                                {pair.citations.map((citation, index) => (
                                  <div key={citation.chunk_id}>
                                    [{index + 1}] {citation.filename}
                                    {citation.page !== null ? ` · 第 ${citation.page} 页` : ''}：
                                    {excerpt(citation.quote, 160)}
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        </div>
                      </section>
                    );
                  })}
                </div>
              </div>
            </div>
          </>
        )}
      </Spin>
    </Modal>
  );
}
