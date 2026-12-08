import { useQuery } from '@tanstack/react-query';
import { getCitationChunk } from '@/api/chunks';
import { ApiError } from '@/api/http';
import { toUserMessage } from '@/utils/errorMessages';

interface UseCitationChunkParams {
  documentId?: string;
  chunkId?: string;
  enabled: boolean;
}

/** 按需加载引用对应的完整切片；接口不可用时返回降级标记。 */
export function useCitationChunk({ documentId, chunkId, enabled }: UseCitationChunkParams) {
  const query = useQuery({
    queryKey: ['citation-chunk', documentId, chunkId],
    queryFn: () => getCitationChunk(documentId!, chunkId!),
    enabled: enabled && Boolean(documentId && chunkId),
    staleTime: 5 * 60_000,
    retry: 1,
  });

  const apiError = query.error instanceof ApiError ? query.error : null;
  // 仅业务约定的“切片不可读/接口未实现”才降级；网络、超时、5xx 必须暴露错误与重试。
  const fallback = Boolean(apiError && (apiError.status === 501 || apiError.code === '4041001'));
  const message = apiError
    ? toUserMessage(apiError.code, apiError.message, apiError.details)
    : null;

  return {
    data: query.data ?? null,
    loading: query.isPending || (query.isFetching && !query.data),
    error: fallback ? null : message,
    traceId: fallback ? undefined : apiError?.traceId,
    fallback,
    refetch: query.refetch,
  };
}
