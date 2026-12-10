import { useCallback, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { deleteSession, listMessages, listSessions } from '@/api/sessions';
import { useAppStore } from '@/store/useAppStore';
import type { Message } from '@/types/session';

const PAGE_SIZE = 20;

function byMessageId(a: Message, b: Message): number {
  return Number(a.message_id) - Number(b.message_id);
}

interface PaginationState {
  key: string;
  olderItems: Message[];
  oldestLoadedPage: number;
}

const SESSION_PAGE_SIZE = 20;
const SESSION_SEARCH_MAX_CHARS = 200;

/** 会话列表：按页加载，由滚动触底触发下一页；搜索交给后端接口。 */
export function useSessions(keyword: string) {
  const query = useInfiniteQuery({
    queryKey: ['sessions', keyword.trim()],
    queryFn: ({ pageParam }) =>
      listSessions({
        page: pageParam,
        page_size: SESSION_PAGE_SIZE,
        q: keyword.trim().slice(0, SESSION_SEARCH_MAX_CHARS) || undefined,
      }),
    initialPageParam: 1,
    getNextPageParam: (lastPage, allPages) => {
      if (lastPage.items.length === 0) return undefined;
      if (allPages.length * lastPage.page_size >= lastPage.total) return undefined;
      return lastPage.page + 1;
    },
    staleTime: 10_000,
  });

  return {
    ...query,
    items: query.data?.pages.flatMap((page) => page.items) ?? [],
    total: query.data?.pages[0]?.total ?? 0,
  };
}

/** 软删会话：同步清理列表、历史缓存与当前会话状态。 */
export function useDeleteSession() {
  const queryClient = useQueryClient();
  const currentSessionId = useAppStore((state) => state.currentSessionId);
  const setCurrentSession = useAppStore((state) => state.setCurrentSession);

  return useMutation({
    mutationFn: (sessionId: string) => deleteSession(sessionId),
    onSuccess: (_result, sessionId) => {
      void queryClient.invalidateQueries({ queryKey: ['sessions'] });
      void queryClient.invalidateQueries({ queryKey: ['messages', sessionId] });
      if (currentSessionId === sessionId) {
        setCurrentSession(null);
      }
    },
    onError: (error) => console.error('[session] 删除会话失败', error),
  });
}

/** 加载会话历史：默认展示最新一页，并支持加载更早消息。 */
export function useSessionMessages(sessionId: string | null) {
  const queryClient = useQueryClient();
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [olderErrorState, setOlderErrorState] = useState<{ key: string; message: string } | null>(
    null,
  );
  const [pagination, setPagination] = useState<PaginationState>({
    key: '',
    olderItems: [],
    oldestLoadedPage: 1,
  });

  const metaQuery = useQuery({
    queryKey: ['messages', sessionId, 'meta'],
    queryFn: () => listMessages(sessionId as string, { page: 1, page_size: 1 }),
    enabled: Boolean(sessionId),
    staleTime: 10_000,
  });

  const latestPage = Math.max(1, Math.ceil((metaQuery.data?.total ?? 0) / PAGE_SIZE));
  const paginationKey = `${sessionId ?? ''}:${latestPage}`;
  const olderError = olderErrorState?.key === paginationKey ? olderErrorState.message : null;
  const activePagination: PaginationState =
    pagination.key === paginationKey
      ? pagination
      : { key: paginationKey, olderItems: [], oldestLoadedPage: latestPage };

  const messagesQuery = useQuery({
    queryKey: ['messages', sessionId, 'page', latestPage, PAGE_SIZE],
    queryFn: () => listMessages(sessionId as string, { page: latestPage, page_size: PAGE_SIZE }),
    enabled: Boolean(sessionId) && metaQuery.isSuccess,
    staleTime: 10_000,
  });

  const refetchHistory = useCallback(async () => {
    if (!sessionId) return { items: [] as Message[], total: 0 };
    await queryClient.invalidateQueries({ queryKey: ['messages', sessionId] });
    const meta = await queryClient.fetchQuery({
      queryKey: ['messages', sessionId, 'meta'],
      queryFn: () => listMessages(sessionId, { page: 1, page_size: 1 }),
      staleTime: 0,
    });
    const page = Math.max(1, Math.ceil(meta.total / PAGE_SIZE));
    const result = await queryClient.fetchQuery({
      queryKey: ['messages', sessionId, 'page', page, PAGE_SIZE],
      queryFn: () => listMessages(sessionId, { page, page_size: PAGE_SIZE }),
      staleTime: 0,
    });
    return { items: result.items, total: meta.total };
  }, [queryClient, sessionId]);

  const loadOlder = async () => {
    const oldestLoadedPage = activePagination.oldestLoadedPage;
    if (!sessionId || oldestLoadedPage <= 1 || loadingOlder) return;
    const page = oldestLoadedPage - 1;
    setLoadingOlder(true);
    setOlderErrorState(null);
    try {
      const result = await listMessages(sessionId, { page, page_size: PAGE_SIZE });
      setPagination((prev) => {
        const current =
          prev.key === paginationKey
            ? prev
            : { key: paginationKey, olderItems: [], oldestLoadedPage };
        const seen = new Set(current.olderItems.map((item) => item.message_id));
        const olderItems = [
          ...result.items.filter((item) => !seen.has(item.message_id)),
          ...current.olderItems,
        ].toSorted(byMessageId);
        return { key: paginationKey, olderItems, oldestLoadedPage: page };
      });
    } catch (error) {
      console.error('[session] 加载更早消息失败', error);
      setOlderErrorState({ key: paginationKey, message: '更早消息加载失败，请重试' });
    } finally {
      setLoadingOlder(false);
    }
  };

  const items = [...activePagination.olderItems, ...(messagesQuery.data?.items ?? [])].toSorted(
    byMessageId,
  );

  return {
    items,
    total: metaQuery.data?.total ?? 0,
    page: latestPage,
    isLoading: metaQuery.isLoading || messagesQuery.isLoading,
    isError: metaQuery.isError || messagesQuery.isError || Boolean(olderError),
    olderError,
    hasOlder: activePagination.oldestLoadedPage > 1,
    loadOlder,
    loadingOlder,
    refetchHistory,
  };
}
