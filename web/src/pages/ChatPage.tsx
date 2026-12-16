import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Card, Drawer, Tag, Typography } from 'antd';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { PanelLeft, PanelRight, Share2 } from 'lucide-react';
import { useParams } from 'react-router-dom';
import { listDocuments } from '@/api/documents';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatEmptyState } from '@/components/chat/ChatEmptyState';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { ResearchChain } from '@/components/chat/ResearchChain';
import { ShareImageModal } from '@/components/chat/ShareImageModal';
import { SessionRail } from '@/components/session/SessionRail';
import { useAskStream } from '@/hooks/useAskStream';
import { useSessionMessages } from '@/hooks/useSession';
import { useAppStore } from '@/store/useAppStore';
import type { Message } from '@/types/session';
import type { FinalAnswerEvent } from '@/types/sse';
import {
  toBubbleItems,
  toResearchChainItems,
  toResearchChainItemsFromMessage,
} from '@/utils/chatAdapters';

/** Ant Design X 问答调研页：会话侧栏 + 对话区 + 可收起的调研过程。 */
export function ChatPage() {
  const { sessionId } = useParams();
  const queryClient = useQueryClient();
  const currentSessionId = useAppStore((state) => state.currentSessionId);
  const currentSession = useAppStore((state) => state.currentSession);
  const setCurrentSession = useAppStore((state) => state.setCurrentSession);
  const selectedDocIds = useAppStore((state) => state.selectedDocIds);
  const activeSessionId = sessionId ?? currentSessionId;
  const session = currentSession?.session_id === activeSessionId ? currentSession : null;
  const allScopeIds = session?.default_document_ids ?? selectedDocIds;

  const [value, setValue] = useState('');
  const [excluded, setExcluded] = useState<{ sessionId: string | null; ids: string[] }>({
    sessionId: null,
    ids: [],
  });
  const [researchOpen, setResearchOpen] = useState(false);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedMessage, setSelectedMessage] = useState<Message | null>(null);
  const [sessionOpen, setSessionOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [scopeExpanded, setScopeExpanded] = useState(false);
  const [hiddenScopeCount, setHiddenScopeCount] = useState(0);
  const scopeListRef = useRef<HTMLDivElement>(null);
  const lastSessionRef = useRef<string | null | undefined>(undefined);
  const activeSessionRef = useRef(activeSessionId);
  const turnRef = useRef(0);

  const history = useSessionMessages(activeSessionId);
  const historyRef = useRef(history);
  const timelineState = useAskStream();
  const { start, stop, settle, reset } = timelineState;

  const documentNames = useQuery({
    queryKey: ['documents', 'scope-names'],
    queryFn: () => listDocuments({ page: 1, page_size: 100 }),
    staleTime: 60_000,
  });
  const nameById = useMemo(
    () => new Map(documentNames.data?.items.map((doc) => [doc.document_id, doc.filename]) ?? []),
    [documentNames.data],
  );

  useEffect(() => {
    historyRef.current = history;
  }, [history]);

  useEffect(() => {
    activeSessionRef.current = activeSessionId;
    const previousSessionId = lastSessionRef.current;
    lastSessionRef.current = activeSessionId;
    if (previousSessionId !== undefined && previousSessionId !== activeSessionId) {
      reset();
      setSelectedRunId(null);
      setSelectedMessage(null);
      setShareOpen(false);
    }
  }, [activeSessionId, reset]);

  const excludedDocIds = excluded.sessionId === activeSessionId ? excluded.ids : [];
  const scopeIds = allScopeIds.filter((id) => !excludedDocIds.includes(id));

  useEffect(() => {
    if (scopeExpanded) return;
    const list = scopeListRef.current;
    if (!list) return;
    const measure = () => {
      const children = Array.from(list.children) as HTMLElement[];
      if (children.length === 0) {
        setHiddenScopeCount(0);
        return;
      }
      const firstTop = children[0].offsetTop;
      const lineHeight = children[0].offsetHeight || 24;
      const rowGap = Number.parseFloat(getComputedStyle(list).rowGap) || 0;
      const hidden = children.filter(
        (child) => child.offsetTop >= firstTop + (lineHeight + rowGap) * 2,
      ).length;
      setHiddenScopeCount(hidden);
    };
    const frame = requestAnimationFrame(measure);
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(list);
    const mutationObserver = new MutationObserver(measure);
    mutationObserver.observe(list, { childList: true, subtree: true, characterData: true });
    return () => {
      cancelAnimationFrame(frame);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [scopeExpanded]);

  const handleFinal = useCallback(
    async (event: FinalAnswerEvent, turn: number) => {
      if (activeSessionRef.current !== activeSessionId || turnRef.current !== turn) return;
      try {
        const refreshed = await historyRef.current.refetchHistory();
        void queryClient.invalidateQueries({ queryKey: ['sessions'] });
        const persisted = refreshed.items.some(
          (item) => item.role === 'assistant' && item.agent_run_id === event.agent_run_id,
        );
        if (persisted && activeSessionRef.current === activeSessionId && turnRef.current === turn) {
          settle();
        }
      } catch (error) {
        console.error('[chat] 历史刷新失败，保留当前答案', error);
      }
    },
    [activeSessionId, queryClient, settle],
  );

  const handleEditQuestion = useCallback(
    (question: string) => {
      // Sender 在 running 时隐藏发送按钮；先中断当前回答，用户才能提交修改后的提问。
      if (timelineState.running) stop();
      setValue(question);
    },
    [stop, timelineState.running],
  );

  const handleSubmit = (question: string) => {
    if (!activeSessionId) return;
    setValue('');
    setSelectedRunId(null);
    setSelectedMessage(null);
    turnRef.current += 1;
    const turn = turnRef.current;
    start(
      {
        session_id: activeSessionId,
        question,
        document_ids: scopeIds,
        max_iterations: 3,
      },
      {
        onStarted: () => {
          void queryClient.invalidateQueries({ queryKey: ['sessions'] });
        },
        onFinal: (event) => handleFinal(event, turn),
        onTitle: (event) => {
          if (event.session_id === activeSessionRef.current && session) {
            setCurrentSession({ ...session, title: event.title });
          }
          void queryClient.invalidateQueries({ queryKey: ['sessions'] });
        },
      },
    );
  };

  const historyChain = useMemo(() => {
    const runs = history.items.filter(
      (item) => item.role === 'assistant' && item.agent_run_id && item.iterations?.length,
    );
    const selectedFromPage = selectedRunId
      ? runs.find((item) => item.agent_run_id === selectedRunId)
      : undefined;
    // 分页切换后旧消息可能不在当前页；用选中时的快照兜底，避免静默改选其他 run。
    const selectedSnapshot =
      selectedRunId && selectedMessage?.agent_run_id === selectedRunId
        ? selectedMessage
        : undefined;
    const target = selectedFromPage ?? selectedSnapshot ?? runs[runs.length - 1];
    return {
      runId: target?.agent_run_id ?? null,
      items: target ? toResearchChainItemsFromMessage(target) : [],
      emptyText: target
        ? '该回答未记录调研过程'
        : '该会话暂无可回放的调研过程；发起提问后可在此查看。',
    };
  }, [history.items, selectedRunId, selectedMessage]);

  const isLiveResearch =
    timelineState.running ||
    (Boolean(timelineState.currentQuestion) && !timelineState.error && !timelineState.aborted);
  // 显式选中历史 run 时，始终覆盖 live 视图；避免终态或历史刷新失败后无法回放。
  const showHistoryChain = !isLiveResearch || Boolean(selectedRunId);
  const displayedRunId = showHistoryChain ? historyChain.runId : null;

  const bubbleItems = useMemo(
    () =>
      toBubbleItems({
        history: history.items,
        currentQuestion: timelineState.currentQuestion,
        running: timelineState.running,
        finalAnswer: timelineState.finalAnswer,
        error: timelineState.error,
        aborted: timelineState.aborted,
        selectedRunId: displayedRunId,
        onEditQuestion: handleEditQuestion,
        onSelectRun: (runId, message) => {
          setSelectedRunId(runId);
          setSelectedMessage(message);
        },
      }),
    [
      history.items,
      timelineState.currentQuestion,
      timelineState.running,
      timelineState.finalAnswer,
      timelineState.error,
      timelineState.aborted,
      displayedRunId,
      handleEditQuestion,
    ],
  );

  const liveChainItems = useMemo(
    () => toResearchChainItems(timelineState.timeline, timelineState.finalAnswer),
    [timelineState.timeline, timelineState.finalAnswer],
  );
  const chainItems = showHistoryChain ? historyChain.items : liveChainItems;
  const chainKey = showHistoryChain
    ? `history-${historyChain.runId ?? 'empty'}`
    : `live-${timelineState.currentQuestion ?? 'running'}`;

  const research = (
    <ResearchChain
      key={chainKey}
      items={chainItems}
      emptyText={showHistoryChain ? historyChain.emptyText : undefined}
    />
  );
  const scopeTags = scopeIds.length ? (
    scopeIds.map((id) => (
      <Tag
        key={id}
        closable
        className="paper-scope-tag"
        onClose={() => setExcluded({ sessionId: activeSessionId, ids: [...excludedDocIds, id] })}
      >
        {nameById.get(id) ?? `${id.slice(0, 8)}…`}
      </Tag>
    ))
  ) : (
    <Tag className="paper-scope-tag">全部就绪文档</Tag>
  );

  return (
    <div className="mx-auto flex h-[calc(100vh-104px)] min-h-[620px] w-full max-w-[1440px] flex-col gap-3">
      {!activeSessionId && (
        <Alert
          type="info"
          showIcon
          title="尚未选择会话"
          description="请先在文档管理页选择文档并发起提问，系统会为本次调研创建会话。"
        />
      )}

      <div className="flex min-h-0 flex-1 gap-3">
        <SessionRail activeSessionId={activeSessionId ?? null} className="hidden xl:flex" />

        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
          <div className="paper-scope-bar flex shrink-0 items-start gap-x-3 gap-y-2 px-3 py-2">
            <Typography.Text strong className="text-brand-dark mt-0.5 shrink-0 text-xs">
              检索范围
            </Typography.Text>
            <div
              ref={scopeListRef}
              className={`paper-scope-tags min-w-0 flex-1${scopeExpanded ? ' is-expanded' : ''}`}
            >
              {scopeTags}
              {excludedDocIds.length > 0 && (
                <Button
                  type="link"
                  size="small"
                  onClick={() => setExcluded({ sessionId: activeSessionId, ids: [] })}
                >
                  恢复全部范围
                </Button>
              )}
              {!session && activeSessionId && (
                <Typography.Text type="secondary" className="text-xs">
                  当前浏览器未保存该会话的范围，默认检索全部就绪文档
                </Typography.Text>
              )}
            </div>
            {(hiddenScopeCount > 0 || scopeExpanded) && (
              <Button
                type="link"
                size="small"
                className="shrink-0 px-0"
                onClick={() => setScopeExpanded((expanded) => !expanded)}
              >
                {scopeExpanded ? '收起' : `+${hiddenScopeCount}`}
              </Button>
            )}
            <Button
              size="small"
              icon={<Share2 size={14} />}
              className="ml-auto shrink-0"
              disabled={!activeSessionId || timelineState.running}
              title={timelineState.running ? '回答完成后可分享' : '分享为图片'}
              onClick={() => setShareOpen(true)}
            >
              分享为图片
            </Button>
          </div>

          {timelineState.error && (
            <Alert type="error" showIcon title="调研未能完成" description={timelineState.error} />
          )}
          {timelineState.aborted && !timelineState.error && (
            <Alert
              type="warning"
              showIcon
              title="调研已停止"
              description="本次未生成完整答案，可重新提问继续调研。"
            />
          )}

          <div className="paper-chat-panel flex min-h-0 flex-1 flex-col overflow-hidden border">
            {history.isError && (
              <Alert
                type="warning"
                showIcon
                title="会话历史加载失败"
                description={
                  history.olderError ?? '当前答案与调研过程仍可查看，稍后可刷新页面重试。'
                }
              />
            )}
            {history.hasOlder && (
              <div className="border-paper-line shrink-0 border-b px-4 py-2">
                <Button
                  type="link"
                  size="small"
                  loading={history.loadingOlder}
                  onClick={history.loadOlder}
                >
                  加载更早消息
                </Button>
              </div>
            )}
            <div className="min-h-0 flex-1">
              {bubbleItems.length === 0 && !timelineState.running ? (
                <ChatEmptyState onPick={setValue} />
              ) : (
                <ChatMessageList items={bubbleItems} />
              )}
            </div>
            <div className="border-paper-line shrink-0 border-t p-3 pr-20 xl:pr-3">
              <ChatComposer
                value={value}
                running={timelineState.running}
                disabled={!activeSessionId}
                onChange={setValue}
                onSubmit={handleSubmit}
                onCancel={stop}
              />
            </div>
          </div>
        </div>

        <Card
          title="调研过程"
          className="paper-research-card hidden shrink-0 overflow-auto xl:block"
          styles={{ body: { padding: 16 } }}
        >
          {research}
        </Card>
      </div>

      <div className="fixed right-6 bottom-6 z-20 flex flex-col gap-2 xl:hidden">
        <Button
          shape="circle"
          size="large"
          icon={<PanelLeft size={16} />}
          aria-label="打开会话"
          title="会话"
          className="paper-research-toggle shadow-md"
          onClick={() => setSessionOpen(true)}
        />
        <Button
          shape="circle"
          size="large"
          icon={<PanelRight size={16} />}
          aria-label="打开调研过程"
          title="调研过程"
          className="paper-research-toggle shadow-md"
          onClick={() => setResearchOpen(true)}
        />
      </div>

      <Drawer
        title="调研过程"
        placement="right"
        size={400}
        open={researchOpen}
        onClose={() => setResearchOpen(false)}
        className="paper-drawer"
      >
        {research}
      </Drawer>
      <Drawer
        title="会话信息"
        placement="left"
        size={320}
        open={sessionOpen}
        onClose={() => setSessionOpen(false)}
        className="paper-drawer"
      >
        <SessionRail
          activeSessionId={activeSessionId ?? null}
          className="border-0 bg-transparent shadow-none"
        />
      </Drawer>
      <ShareImageModal
        open={shareOpen}
        sessionId={activeSessionId ?? null}
        title={session?.title ?? '对话分享'}
        onClose={() => setShareOpen(false)}
      />
    </div>
  );
}
