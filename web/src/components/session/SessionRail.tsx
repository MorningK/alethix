import { useDeferredValue, useEffect, useRef, useState, type UIEvent } from 'react';
import { Alert, Button, Empty, Input, Popconfirm, Spin, Tooltip, Typography } from 'antd';
import { MessageSquareText, Plus, Search, Trash2 } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { useCreateSession } from '@/hooks/useCreateSession';
import { useDeleteSession, useSessions } from '@/hooks/useSession';
import { useAppStore } from '@/store/useAppStore';
import { formatTime } from '@/utils/format';
import type { SessionSummary } from '@/types/session';

interface SessionRailProps {
  activeSessionId: string | null;
  className?: string;
}

/** 会话侧栏：列表、搜索、切换、新建与软删。 */
export function SessionRail({ activeSessionId, className = '' }: SessionRailProps) {
  const navigate = useNavigate();
  const createSession = useCreateSession();
  const deleteSession = useDeleteSession();
  const setCurrentSession = useAppStore((state) => state.setCurrentSession);
  const [keyword, setKeyword] = useState('');
  const deferredKeyword = useDeferredValue(keyword);
  const sessions = useSessions(deferredKeyword);
  const items = sessions.items;
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = sessions;
  const scrollRef = useRef<HTMLDivElement>(null);
  const loadMoreRef = useRef<HTMLDivElement>(null);

  const handleScroll = (event: UIEvent<HTMLDivElement>) => {
    const element = event.currentTarget;
    const nearBottom = element.scrollTop + element.clientHeight >= element.scrollHeight - 200;
    if (nearBottom && hasNextPage && !isFetchingNextPage && !isFetchNextPageError) {
      void fetchNextPage();
    }
  };

  useEffect(() => {
    const target = loadMoreRef.current;
    if (!target || !hasNextPage || isFetchingNextPage || isFetchNextPageError) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting) void fetchNextPage();
      },
      { root: scrollRef.current, rootMargin: '200px' },
    );
    observer.observe(target);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);

  const selectSession = (item: SessionSummary) => {
    setCurrentSession(item);
    navigate(`/chat/${item.session_id}`);
  };

  const removeSession = async (sessionId: string) => {
    try {
      await deleteSession.mutateAsync(sessionId);
      if (sessionId === activeSessionId) {
        setCurrentSession(null);
        navigate('/chat');
      }
    } catch {
      // useDeleteSession 已记录错误状态，保留当前会话与调研流。
    }
  };

  return (
    <aside className={`paper-session-rail flex flex-col ${className}`} aria-label="会话列表">
      <div className="border-paper-line flex items-center justify-between border-b px-3 py-3">
        <Typography.Text strong className="text-ink">
          调研会话
        </Typography.Text>
        <Button
          type="primary"
          size="small"
          icon={<Plus size={14} />}
          loading={createSession.isPending}
          onClick={() => {
            createSession.reset();
            createSession.mutate();
          }}
        >
          新建
        </Button>
      </div>

      {(createSession.isError || deleteSession.isError) && (
        <div className="mt-2 px-3" role="alert">
          <Alert
            type="error"
            showIcon
            className="paper-alert"
            title={createSession.isError ? '新建会话失败，请重试' : '删除会话失败，请重试'}
          />
        </div>
      )}

      <div className="px-3 py-2">
        <Input
          allowClear
          size="small"
          prefix={<Search size={14} />}
          placeholder="搜索会话标题或消息"
          maxLength={200}
          value={keyword}
          onChange={(event) => {
            setKeyword(event.target.value);
            scrollRef.current?.scrollTo({ top: 0 });
          }}
          aria-label="搜索会话"
        />
      </div>

      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="min-h-0 flex-1 overflow-y-auto px-2 pb-2"
      >
        {sessions.isLoading && (
          <div className="flex justify-center py-8">
            <Spin size="small" />
          </div>
        )}

        {sessions.isError && (
          <Alert
            type="warning"
            showIcon
            className="paper-alert m-2"
            title="会话列表加载失败"
            description="历史消息仍可通过原链接查看，稍后可刷新页面重试。"
          />
        )}

        {!sessions.isLoading && !sessions.isError && items.length === 0 && (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={keyword ? '没有匹配的会话' : '暂无会话'}
            className="paper-empty py-6"
          />
        )}

        <div className="flex flex-col gap-1">
          {items.map((item) => {
            const active = item.session_id === activeSessionId;
            return (
              <div
                key={item.session_id}
                className={`paper-session-item flex items-start gap-2 ${active ? 'is-active' : ''}`}
                role="button"
                tabIndex={0}
                onClick={() => selectSession(item)}
                onKeyDown={(event) => {
                  if (event.target !== event.currentTarget) return;
                  if (event.key === 'Enter') {
                    selectSession(item);
                    return;
                  }
                  if (event.key === ' ') {
                    event.preventDefault();
                    selectSession(item);
                  }
                }}
              >
                <MessageSquareText className="text-brand mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <Tooltip title={item.title || '未命名会话'} placement="top">
                    <Typography.Text strong className="block truncate text-sm">
                      {item.title || '未命名会话'}
                    </Typography.Text>
                  </Tooltip>
                  <Typography.Text type="secondary" className="block text-xs">
                    {formatTime(item.updated_at ?? item.created_at)}
                  </Typography.Text>
                </div>
                <Popconfirm
                  title="删除该会话？"
                  description="会话将从列表中移除，历史问答记录保留。"
                  okText="删除"
                  cancelText="取消"
                  onConfirm={() => void removeSession(item.session_id)}
                >
                  <Tooltip title="删除会话">
                    <Button
                      type="text"
                      size="small"
                      danger
                      icon={<Trash2 size={14} />}
                      aria-label={`删除会话 ${item.title || item.session_id.slice(0, 8)}`}
                      onClick={(event) => event.stopPropagation()}
                    />
                  </Tooltip>
                </Popconfirm>
              </div>
            );
          })}
        </div>
        <div ref={loadMoreRef} className="h-px" aria-hidden="true" />

        {sessions.isFetchingNextPage && (
          <div className="flex justify-center py-3">
            <Spin size="small" />
          </div>
        )}
        {isFetchNextPageError && (
          <div className="flex justify-center py-2">
            <Button size="small" onClick={() => void fetchNextPage()}>
              加载更多失败，重试
            </Button>
          </div>
        )}
      </div>

      <div className="border-paper-line text-ink-muted mt-auto border-t px-3 py-3 text-xs leading-5">
        共 {sessions.total} 个会话 · 切换或删除会停止当前调研流
      </div>
    </aside>
  );
}
